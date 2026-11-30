"""Concurrent WAV-to-audio conversion job runner with optional tagging & transcription."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
from dataclasses import replace
import logging
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from chapelsound.archive import run_archive
from chapelsound.autotag import apply_metadata_autofill
from chapelsound.db import LectureIndexDB
from chapelsound.ffmpeg_runner import (
    build_ffmpeg_command,
    probe_audio_duration,
    run_ffmpeg_cancellable,
)
from chapelsound.fs_utils import (
    build_archive_destinations,
    build_output_destinations,
    compute_sha256_cancellable,
    find_source_files,
    format_bytes,
    is_cloud_only_stat,
    safe_rel_key,
)
from chapelsound.metadata import format_meta_summary, write_audio_metadata
from chapelsound.models import AudioMetadata, ConversionOptions
from chapelsound.scanner import is_cache_valid
from chapelsound.transcriber import transcribe_and_embed


def _build_track_metadata(
    options: ConversionOptions,
    wav_path: Path,
    track_index_1based: int,
    total_tracks: int,
    wav_checksum: str,
) -> AudioMetadata:
    base = options.metadata_template
    if base is None:
        meta = AudioMetadata()
    else:
        meta = replace(
            base,
            chapters=list(base.chapters),
            synced_lyrics=list(base.synced_lyrics),
            custom_tags=dict(base.custom_tags),
        )
    if options.metadata_title_from_filename and not meta.title.strip():
        meta.title = wav_path.stem
    if options.metadata_auto_track and not meta.track_number.strip():
        track_num = options.metadata_track_start + track_index_1based - 1
        meta.track_number = f"{track_num}/{total_tracks}"
    if wav_checksum and not meta.source_sha256.strip():
        meta.source_sha256 = wav_checksum
    return apply_metadata_autofill(meta, wav_path, options)


def run_conversion_job(
    options: ConversionOptions,
    db: LectureIndexDB,
    logger: logging.Logger,
    ui_queue: queue.Queue[tuple],
    cancel_event: threading.Event,
    target_files: list[Path] | None = None,
    target_destinations: dict[Path, Path] | None = None,
) -> dict[str, int]:
    """Convert target .wav files (or full folder) concurrently via ffmpeg."""
    source_path = options.source_path
    output_path = options.output_path
    encode_profile = options.encode_profile
    preset_name = options.preset_display_name
    workers = max(1, options.workers)
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    stats = {
        "found": 0,
        "converted": 0,
        "skipped": 0,
        "failed": 0,
        "cloud_skipped": 0,
    }
    stats_lock = threading.Lock()
    transcribe_lock = threading.Lock()
    completed_count = 0
    file_fractions: dict[int, float] = {}
    last_progress_emit = 0.0
    is_targeted = target_files is not None

    logger.info(
        "=== Conversion started | fmt=%s | preset=%s | q=%s | ch=%d | sr=%s | workers=%d | target=%s ===",
        options.output_format,
        preset_name,
        options.quality,
        options.channels,
        options.sample_rate,
        workers,
        f"{len(target_files)} selected file(s)" if target_files is not None else source_path,
    )

    try:
        if target_files is not None:
            wav_files = [p.resolve() for p in target_files]
        elif source_path.is_file():
            wav_files = [source_path.resolve()]
            is_targeted = True
        else:
            wav_files = find_source_files(source_path, logger, cancel_event)

        stats["found"] = len(wav_files)
        total_files = max(stats["found"], 1)
        computed_destinations = build_output_destinations(
            wav_files, source_path, output_path, options
        )
        archive_destinations = build_archive_destinations(
            wav_files, source_path, output_path, options
        )
        if target_destinations:
            resolved_dest_map = {k.resolve(): v for k, v in target_destinations.items()}
            destinations = [
                resolved_dest_map.get(wav_p.resolve(), computed_destinations[i])
                for i, wav_p in enumerate(wav_files)
            ]
        else:
            destinations = computed_destinations

        ui_queue.put(("init_progress", stats["found"]))
        ui_queue.put(("stats", dict(stats)))

        if not wav_files or cancel_event.is_set():
            return stats

        existing_map = db.get_records_map()

        def _process_one(idx: int, wav_path: Path) -> None:
            if cancel_event.is_set():
                return

            def _finish_item(rec: dict[str, object], bucket: str) -> None:
                nonlocal completed_count
                with stats_lock:
                    stats[bucket] += 1
                    completed_count += 1
                    file_fractions.pop(idx, None)
                    overall = completed_count / total_files
                    ui_queue.put(
                        ("progress", completed_count, overall, dict(stats), rec)
                    )

            def _on_encode_progress(fraction: float) -> None:
                nonlocal last_progress_emit
                with stats_lock:
                    file_fractions[idx] = fraction
                    overall = (
                        completed_count + sum(file_fractions.values())
                    ) / total_files
                    now = time.monotonic()
                    if fraction < 1.0 and now - last_progress_emit < 0.1:
                        return
                    last_progress_emit = now
                    ui_queue.put(
                        ("encode_progress", overall, completed_count, dict(stats))
                    )

            wav_key = str(wav_path)
            cached = existing_map.get(wav_key)
            rel_key = (
                str(cached["rel_key"])
                if cached and is_targeted and cached.get("rel_key")
                else safe_rel_key(wav_path, source_path)
            )
            mp3_path = destinations[idx - 1]
            flac_path = archive_destinations[idx - 1]
            want_archive = (
                options.keep_flac
                and options.output_format != "flac"
                and flac_path.resolve() != mp3_path.resolve()
            )

            ui_queue.put(("current", f"[{idx}/{stats['found']}] {rel_key}"))

            try:
                st = wav_path.stat()
                wav_size = st.st_size
                wav_mtime_ns = st.st_mtime_ns
                is_cloud = is_cloud_only_stat(st)
            except FileNotFoundError:
                logger.warning("File missing before conversion: %s", wav_path)
                rec = db.upsert_record(
                    {
                        **(cached or {}),
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": int((cached or {}).get("wav_size") or 0),
                        "wav_mtime_ns": int((cached or {}).get("wav_mtime_ns") or 0),
                        "wav_checksum": str((cached or {}).get("wav_checksum") or ""),
                        "mp3_size": (cached or {}).get("mp3_size"),
                        "mp3_checksum": str((cached or {}).get("mp3_checksum") or ""),
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "missing",
                        "availability": "missing",
                        "file_state": "missing",
                        "notes": "Source WAV file not found on disk",
                        "last_error": "File not found",
                    }
                )
                _finish_item(rec, "failed")
                return
            except OSError as exc:
                logger.exception("Failed to stat %s", wav_path)
                rec = db.upsert_record(
                    {
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": 0,
                        "wav_mtime_ns": 0,
                        "wav_checksum": "",
                        "mp3_size": None,
                        "mp3_checksum": "",
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "failed",
                        "availability": "local",
                        "file_state": "inaccessible",
                        "notes": str(exc),
                        "last_error": str(exc),
                    }
                )
                _finish_item(rec, "failed")
                return

            availability = "cloud_only" if is_cloud else "local"
            old_wav_sum = str((cached or {}).get("wav_checksum") or "")
            wav_checksum = (
                old_wav_sum
                if (
                    cached is not None
                    and cached.get("wav_size") == wav_size
                    and cached.get("wav_mtime_ns") == wav_mtime_ns
                )
                else ""
            )

            if not is_cloud and not wav_checksum:
                try:
                    wav_checksum = (
                        compute_sha256_cancellable(wav_path, cancel_event) or ""
                    )
                except OSError:
                    wav_checksum = ""
                if cancel_event.is_set():
                    return

            if is_cache_valid(
                cached,
                wav_size,
                wav_mtime_ns,
                wav_checksum,
                mp3_path,
                encode_profile,
                options.force,
            ):
                mp3_st = mp3_path.stat()
                mp3_sum = str((cached or {}).get("mp3_checksum") or "")
                if not mp3_sum and not is_cloud_only_stat(mp3_st):
                    with contextlib.suppress(OSError):
                        mp3_sum = (
                            compute_sha256_cancellable(mp3_path, cancel_event) or ""
                        )
                cached_profile = str((cached or {}).get("encode_profile") or "")
                external_mp3 = cached is None or cached_profile == "external"
                logger.info("Skipping unchanged file: %s", rel_key)
                rec = db.upsert_record(
                    {
                        **(cached or {}),
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": wav_size,
                        "wav_mtime_ns": wav_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": mp3_st.st_size,
                        "mp3_checksum": mp3_sum,
                        "encode_profile": (
                            "external" if external_mp3 else encode_profile
                        ),
                        "preset_name": (
                            "(Pre-existing)" if external_mp3 else preset_name
                        ),
                        "status": "skipped",
                        "availability": availability,
                        "file_state": "cloud_only" if is_cloud else "ok",
                        "notes": (
                            "Skipped (cloud-only WAV, MP3 already up to date)"
                            if is_cloud
                            else (
                                "Skipped (pre-existing MP3 is newer than the WAV)"
                                if external_mp3
                                else "Skipped (already converted with current profile)"
                            )
                        ),
                        "last_error": None,
                    }
                )
                _finish_item(rec, "skipped")
                return

            # Protect OneDrive cloud-only placeholders unless explicitly allowed
            if is_cloud and not options.allow_cloud_download:
                logger.warning(
                    "Skipping OneDrive cloud-only placeholder (download disabled): %s",
                    rel_key,
                )
                rec = db.upsert_record(
                    {
                        **(cached or {}),
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": wav_size,
                        "wav_mtime_ns": wav_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": (cached or {}).get("mp3_size"),
                        "mp3_checksum": str((cached or {}).get("mp3_checksum") or ""),
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "pending",
                        "availability": "cloud_only",
                        "file_state": "cloud_only",
                        "notes": "Skipped: OneDrive cloud-only placeholder (enable download or convert individually)",
                        "last_error": None,
                    }
                )
                _finish_item(rec, "cloud_skipped")
                return

            try:
                mp3_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.error("Failed creating parent folder for %s: %s", mp3_path, exc)
                rec = db.upsert_record(
                    {
                        **(cached or {}),
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": wav_size,
                        "wav_mtime_ns": wav_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": None,
                        "mp3_checksum": "",
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "failed",
                        "availability": availability,
                        "file_state": "inaccessible",
                        "notes": str(exc),
                        "last_error": str(exc),
                    }
                )
                _finish_item(rec, "failed")
                return

            # Bug Fix #5: Preserve real output suffix on the temp file
            tmp_mp3 = mp3_path.with_name(
                f".{mp3_path.stem}.{os.getpid()}_{threading.get_ident()}.tmp{mp3_path.suffix}"
            )
            cmd = build_ffmpeg_command(wav_path, tmp_mp3, options)
            duration = probe_audio_duration(
                wav_path, options.ffmpeg_exe, cancel_event
            )
            _on_encode_progress(0.0)

            logger.info("Converting %s -> %s (%s)", rel_key, mp3_path, preset_name)
            try:
                returncode, stderr_text, was_cancelled = run_ffmpeg_cancellable(
                    cmd,
                    creation_flags,
                    cancel_event,
                    total_duration=duration,
                    progress_callback=_on_encode_progress,
                )
                if was_cancelled:
                    logger.warning("Cancelled encoding of %s", rel_key)
                    return

                if returncode == 0 and tmp_mp3.exists():
                    # After ffmpeg opens a cloud-only file, OneDrive hydrates it locally
                    post_st = wav_path.stat()
                    post_is_cloud = is_cloud_only_stat(post_st)
                    if not wav_checksum and not post_is_cloud:
                        wav_checksum = (
                            compute_sha256_cancellable(wav_path, cancel_event) or ""
                        )

                    conversion_note = f"Converted ({preset_name})"
                    set_id_val = str((cached or {}).get("set_id") or "")
                    meta_summary_val = str((cached or {}).get("meta_summary") or "")
                    track_meta: AudioMetadata | None = None

                    if options.embed_metadata:
                        track_meta = _build_track_metadata(
                            options,
                            wav_path,
                            idx,
                            stats["found"],
                            wav_checksum,
                        )
                        try:
                            write_audio_metadata(tmp_mp3, track_meta)
                            set_id_val = options.metadata_set_id
                            meta_summary_val = format_meta_summary(track_meta)
                            conversion_note += " + tags"
                        except Exception as meta_exc:
                            logger.warning(
                                "Metadata write failed for %s: %s", rel_key, meta_exc
                            )
                            conversion_note += f"; tag error: {meta_exc}"

                    tmp_mp3.replace(mp3_path)

                    if options.transcription and options.transcription.enabled:
                        with transcribe_lock:
                            if not cancel_event.is_set():
                                try:
                                    ui_queue.put(
                                        (
                                            "current",
                                            f"[{idx}/{stats['found']}] Transcribing {mp3_path.name}...",
                                        )
                                    )
                                    tr_res = transcribe_and_embed(
                                        mp3_path,
                                        options.transcription,
                                        db=None,
                                        cancel_event=cancel_event,
                                        ffmpeg_exe=options.ffmpeg_exe,
                                    )
                                    conversion_note += (
                                        f" + transcript ({len(tr_res.text)} chars)"
                                    )
                                except Exception as tr_exc:
                                    logger.warning(
                                        "Transcription failed for %s: %s",
                                        rel_key,
                                        tr_exc,
                                    )
                                    conversion_note += f"; transcript error: {tr_exc}"

                    archive_result = None
                    if want_archive:
                        # Only delete the WAV when the FLAC replaces it in the
                        # same folder, so the index can keep pointing at a real
                        # source file after re-keying.
                        same_folder = (
                            flac_path.parent.resolve() == wav_path.parent.resolve()
                        )
                        may_delete = (
                            options.delete_wav_after_verify
                            and options.naming_mode == "source"
                            and same_folder
                            and not post_is_cloud
                        )
                        ui_queue.put(
                            (
                                "current",
                                f"[{idx}/{stats['found']}] Verifying archive {flac_path.name}...",
                            )
                        )
                        archive_result = run_archive(
                            wav_path,
                            mp3_path,
                            flac_path,
                            options,
                            logger=logger,
                            cancel_event=cancel_event,
                            metadata=track_meta,
                            delete_source=may_delete,
                        )
                        if archive_result.ok:
                            conversion_note += (
                                " + FLAC archive (verified)"
                                if not archive_result.source_deleted
                                else " + FLAC archive (WAV removed)"
                            )
                        else:
                            conversion_note += f"; FLAC archive failed: {archive_result.notes}"

                    mp3_size = mp3_path.stat().st_size
                    mp3_sum = compute_sha256_cancellable(mp3_path, cancel_event) or ""

                    logger.info("Converted %s (%s)", rel_key, format_bytes(mp3_size))
                    if not mp3_sum and cancel_event.is_set():
                        conversion_note += "; checksum deferred (cancelled)"

                    flac_fields: dict[str, object] = {}
                    record_key = wav_key
                    record_rel_key = rel_key
                    record_size = post_st.st_size
                    record_mtime = post_st.st_mtime_ns
                    record_checksum = wav_checksum
                    if archive_result is not None and archive_result.ok:
                        flac_fields = {
                            "flac_path": str(archive_result.flac_path or ""),
                            "flac_size": archive_result.flac_size,
                            "flac_checksum": archive_result.flac_checksum,
                            "archive_state": archive_result.state,
                            "archive_verified_at": db.now_iso(),
                        }
                        if archive_result.source_deleted and archive_result.flac_path:
                            flac_path_final = archive_result.flac_path
                            try:
                                flac_st = flac_path_final.stat()
                                record_key = str(flac_path_final)
                                record_rel_key = safe_rel_key(
                                    flac_path_final, source_path
                                )
                                record_size = flac_st.st_size
                                record_mtime = flac_st.st_mtime_ns
                                record_checksum = archive_result.flac_checksum
                            except OSError:
                                pass
                            flac_fields["source_kind"] = "flac"
                            flac_fields["previous_wav_path"] = wav_key
                    elif want_archive:
                        flac_fields = {
                            "flac_path": str(flac_path),
                            "flac_size": None,
                            "flac_checksum": "",
                            "archive_state": (
                                archive_result.state if archive_result else "skipped"
                            ),
                        }

                    record = {
                        **(cached or {}),
                        "wav_path": record_key,
                        "rel_key": record_rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": record_size,
                        "wav_mtime_ns": record_mtime,
                        "wav_checksum": record_checksum,
                        "mp3_size": mp3_size,
                        "mp3_checksum": mp3_sum,
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "converted",
                        "availability": "cloud_only" if post_is_cloud else "local",
                        "file_state": "ok",
                        "previous_wav_path": str(
                            (cached or {}).get("previous_wav_path") or ""
                        ),
                        "old_mp3_path": "",
                        "set_id": set_id_val,
                        "meta_summary": meta_summary_val,
                        "notes": conversion_note,
                        "last_error": None,
                        **flac_fields,
                    }
                    if record_key != wav_key:
                        rec = db.rekey_record(wav_key, record)
                    else:
                        rec = db.upsert_record(record)
                    _finish_item(rec, "converted")
                else:
                    err_msg = stderr_text or f"ffmpeg exited with code {returncode}"
                    err_summary = err_msg.splitlines()[-1]
                    logger.error("Failed converting %s: %s", rel_key, err_summary)
                    rec = db.upsert_record(
                        {
                            **(cached or {}),
                            "wav_path": wav_key,
                            "rel_key": rel_key,
                            "mp3_path": str(mp3_path),
                            "wav_size": wav_size,
                            "wav_mtime_ns": wav_mtime_ns,
                            "wav_checksum": wav_checksum,
                            "mp3_size": None,
                            "mp3_checksum": "",
                            "encode_profile": encode_profile,
                            "preset_name": preset_name,
                            "status": "failed",
                            "availability": availability,
                            "file_state": "inaccessible",
                            "notes": err_summary[:240],
                            "last_error": err_msg[:4000],
                        }
                    )
                    _finish_item(rec, "failed")
            except FileNotFoundError:
                logger.critical("ffmpeg executable not found: %s", options.ffmpeg_exe)
                rec = db.upsert_record(
                    {
                        **(cached or {}),
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": wav_size,
                        "wav_mtime_ns": wav_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": None,
                        "mp3_checksum": "",
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "failed",
                        "availability": availability,
                        "file_state": "inaccessible",
                        "notes": f"ffmpeg not found: {options.ffmpeg_exe}",
                        "last_error": f"ffmpeg not found: {options.ffmpeg_exe}",
                    }
                )
                cancel_event.set()
                _finish_item(rec, "failed")
            except Exception as exc:
                logger.exception("Unexpected error converting %s", rel_key)
                rec = db.upsert_record(
                    {
                        **(cached or {}),
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": wav_size,
                        "wav_mtime_ns": wav_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": None,
                        "mp3_checksum": "",
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "failed",
                        "availability": availability,
                        "file_state": "inaccessible",
                        "notes": str(exc)[:240],
                        "last_error": str(exc),
                    }
                )
                _finish_item(rec, "failed")
            finally:
                with contextlib.suppress(OSError):
                    if tmp_mp3.exists():
                        tmp_mp3.unlink()

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(_process_one, idx, wav_path)
                for idx, wav_path in enumerate(wav_files, start=1)
            ]
            for fut in as_completed(futures):
                if cancel_event.is_set():
                    for pending_fut in futures:
                        pending_fut.cancel()
                with contextlib.suppress(Exception):
                    fut.result()

    finally:
        if cancel_event.is_set():
            logger.warning("Conversion stopped due to cancellation.")
        logger.info(
            "=== Conversion finished | found=%d converted=%d skipped=%d "
            "cloud_skipped=%d failed=%d ===",
            stats["found"],
            stats["converted"],
            stats["skipped"],
            stats["cloud_skipped"],
            stats["failed"],
        )
        ui_queue.put(("done", dict(stats)))

    return stats
