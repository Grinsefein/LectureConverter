"""WAV/MP3 scanning, SHA-256 verification, and rename/alteration detection."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import queue
import threading

from chapelsound.db import LectureIndexDB
from chapelsound.fs_utils import (
    build_output_destinations,
    compute_sha256_cancellable,
    find_source_files,
    is_cloud_only_stat,
    safe_rel_key,
)
from chapelsound.models import ConversionOptions


def _build_mp3_size_index(
    roots: list[Path],
    logger: logging.Logger,
    cancel_event: threading.Event | None = None,
    extensions: tuple[str, ...] = (".mp3",),
) -> dict[int, list[Path]]:
    """Index local output files by byte size without reading contents (OneDrive-safe)."""
    by_size: dict[int, list[Path]] = {}
    wanted = tuple(e.lower() for e in extensions)
    seen_roots: set[Path] = set()

    def _on_err(exc: OSError) -> None:
        logger.debug("Skipping inaccessible folder during MP3 scan: %s", exc)

    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        resolved = root.resolve()
        if any(resolved == prev or resolved.is_relative_to(prev) for prev in seen_roots):
            continue
        seen_roots.add(resolved)

        for r_str, dirs, files in os.walk(resolved, onerror=_on_err):
            if cancel_event is not None and cancel_event.is_set():
                return by_size
            dirs.sort()
            r_path = Path(r_str)
            for name in files:
                lower = name.lower()
                if not lower.endswith(wanted) or ".tmp." in lower:
                    continue
                mp3_p = r_path / name
                try:
                    st = mp3_p.stat()
                except OSError:
                    continue
                if st.st_size > 0 and not is_cloud_only_stat(st):
                    by_size.setdefault(st.st_size, []).append(mp3_p)
    return by_size


def _find_matching_mp3_by_checksum(
    target_checksum: str,
    target_size: int | None,
    mp3_size_index: dict[int, list[Path]],
    mp3_hash_cache: dict[Path, str],
    exclude_paths: set[Path] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path | None:
    """Locate a renamed MP3 by pre-filtering on exact byte size and verifying SHA-256."""
    if not target_checksum or not target_size or target_size <= 0:
        return None
    candidates = mp3_size_index.get(target_size, [])
    for candidate in candidates:
        if cancel_event is not None and cancel_event.is_set():
            return None
        if exclude_paths and candidate in exclude_paths:
            continue
        cached = mp3_hash_cache.get(candidate)
        if cached is None:
            try:
                digest = compute_sha256_cancellable(candidate, cancel_event)
            except OSError:
                continue
            if digest is None:
                return None
            mp3_hash_cache[candidate] = digest
            cached = digest
        if cached == target_checksum:
            return candidate
    return None


def mp3_is_at_least_as_new(mp3_path: Path, wav_mtime_ns: int) -> bool:
    """True when a pre-existing output is not older than its WAV source."""
    try:
        mp3_st = mp3_path.stat()
    except OSError:
        return False
    if is_cloud_only_stat(mp3_st):
        return True
    return mp3_st.st_mtime_ns >= wav_mtime_ns


def is_cache_valid(
    cached: dict[str, object] | None,
    wav_size: int,
    wav_mtime_ns: int,
    wav_checksum: str,
    mp3_path: Path,
    encode_profile: str,
    force: bool,
) -> bool:
    if force:
        return False
    if not mp3_path.exists():
        return False
    try:
        mp3_st = mp3_path.stat()
        if mp3_st.st_size <= 0:
            return False
    except OSError:
        return False

    if cached is None:
        return is_cloud_only_stat(mp3_st) or mp3_st.st_mtime_ns >= wav_mtime_ns

    cached_profile = str(cached.get("encode_profile") or "")
    if cached_profile == "external":
        return is_cloud_only_stat(mp3_st) or mp3_st.st_mtime_ns >= wav_mtime_ns

    if cached.get("status") not in ("converted", "skipped"):
        return False
    if cached.get("mp3_path") != str(mp3_path):
        return False
    if cached.get("encode_profile") != encode_profile:
        return False

    old_sum = str(cached.get("wav_checksum") or "")
    if wav_checksum and old_sum and cached.get("wav_size") == wav_size:
        return wav_checksum == old_sum

    return (
        cached.get("wav_size") == wav_size
        and cached.get("wav_mtime_ns") == wav_mtime_ns
    )


def _choose_best_missing_match(
    new_wav_path: Path, candidates: list[dict[str, object]]
) -> dict[str, object]:
    """Pick the most plausible missing record when multiple identical files are missing."""
    new_stem = new_wav_path.stem.lower()
    new_parent = new_wav_path.parent
    best_idx = 0
    best_score = -1
    for i, cand in enumerate(candidates):
        old_p = Path(str(cand["wav_path"]))
        score = 0
        if old_p.parent == new_parent:
            score += 4
        if old_p.stem.lower() == new_stem:
            score += 2
        if cand.get("status") in ("converted", "skipped"):
            score += 1
        if score > best_score:
            best_score = score
            best_idx = i
    return candidates.pop(best_idx)


def _inspect_mp3_for_record(
    mp3_path: Path,
    old_rec: dict[str, object] | None,
    mp3_size_index: dict[int, list[Path]],
    mp3_hash_cache: dict[Path, str],
    deep_verify: bool,
    cancel_event: threading.Event | None,
) -> tuple[int | None, str, str, str, str]:
    """Inspect expected output audio file.

    Returns ``(mp3_size, mp3_checksum, mp3_state, found_other_mp3_path, note)``
    where ``mp3_state`` is one of:
    ``'ok'``, ``'cloud_only'``, ``'altered'``, ``'missing'``, ``'renamed'``, ``'none'``.
    """
    old_mp3_sum = str((old_rec or {}).get("mp3_checksum") or "")
    old_mp3_size = (old_rec or {}).get("mp3_size")
    old_status = str((old_rec or {}).get("status") or "")

    if mp3_path.exists():
        try:
            mp3_st = mp3_path.stat()
        except OSError as exc:
            return None, "", "missing", "", f"Cannot stat MP3: {exc}"

        if mp3_st.st_size <= 0:
            return 0, "", "missing", "", "Output MP3 is empty (0 bytes)"

        if is_cloud_only_stat(mp3_st):
            kept_sum = (
                old_mp3_sum
                if old_rec and old_rec.get("mp3_size") == mp3_st.st_size
                else ""
            )
            return mp3_st.st_size, kept_sum, "cloud_only", "", ""

        need_hash = (
            deep_verify
            or not old_mp3_sum
            or (old_rec is not None and old_rec.get("mp3_path") != str(mp3_path))
            or (old_rec is not None and old_rec.get("mp3_size") != mp3_st.st_size)
        )
        mp3_sum = old_mp3_sum
        if need_hash:
            digest = mp3_hash_cache.get(mp3_path)
            if digest is None:
                digest = compute_sha256_cancellable(mp3_path, cancel_event)
                if digest is None:
                    return mp3_st.st_size, old_mp3_sum, "ok", "", ""
                mp3_hash_cache[mp3_path] = digest
            mp3_sum = digest

        if old_mp3_sum and mp3_sum and old_mp3_sum != mp3_sum:
            return (
                mp3_st.st_size,
                mp3_sum,
                "altered",
                "",
                "Output MP3 content was modified externally",
            )
        return mp3_st.st_size, mp3_sum, "ok", "", ""

    if old_rec is not None and (old_status in ("converted", "skipped") or old_mp3_sum):
        found = _find_matching_mp3_by_checksum(
            old_mp3_sum,
            int(old_mp3_size) if old_mp3_size is not None else None,
            mp3_size_index,
            mp3_hash_cache,
            cancel_event=cancel_event,
        )
        if found is not None:
            return (
                None,
                "",
                "renamed",
                str(found),
                f"Expected MP3 missing; matching MP3 found at {found.name}",
            )
        return None, "", "missing", "", "Expected MP3 file is missing"

    return None, "", "none", "", ""


def scan_wav_files_into_index(
    options: ConversionOptions,
    db: LectureIndexDB,
    logger: logging.Logger,
    ui_queue: queue.Queue[tuple] | None = None,
    cancel_event: threading.Event | None = None,
    deep_verify: bool = False,
    target_files: list[Path] | None = None,
) -> dict[str, int]:
    """Scan WAV files, compute SHA-256 checksums, and detect renames/alterations."""
    source_path = options.source_path
    output_path = options.output_path
    encode_profile = options.encode_profile
    preset_name = options.preset_display_name

    summary = {
        "indexed": 0,
        "missing": 0,
        "altered": 0,
        "renamed": 0,
        "cloud_only": 0,
        "db_errors": 0,
    }

    records_to_upsert: list[dict[str, object]] = []
    new_path_items: list[dict[str, object]] = []
    processed_new_keys: set[str] = set()
    missing_candidates: dict[str, dict[str, object]] = {}
    missing_by_sig: dict[tuple[int, str], list[dict[str, object]]] = {}
    db_write_failed = False

    def _archive_fields(rec: dict[str, object]) -> dict[str, object]:
        """Describe the lossless archive that belongs to a source record."""
        raw_source = str(rec.get("wav_path") or "")
        if not raw_source:
            return {}
        source = Path(raw_source)
        if source.suffix.lower() == ".flac":
            return {
                "source_kind": "flac",
                "flac_path": str(source),
                "flac_size": rec.get("wav_size"),
                "flac_checksum": str(rec.get("wav_checksum") or ""),
                "archive_state": "source",
            }
        flac = source.with_suffix(".flac")
        try:
            exists = flac.is_file()
        except OSError:
            exists = False
        if not exists:
            return {
                "source_kind": "wav",
                "flac_path": "",
                "flac_size": None,
                "flac_checksum": "",
                "archive_state": (
                    "missing"
                    if str(rec.get("status") or "") in ("converted", "skipped")
                    else "none"
                ),
            }
        try:
            st = flac.stat()
        except OSError:
            return {"source_kind": "wav", "archive_state": "inaccessible"}
        reusable = (
            str(rec.get("flac_path") or "") == str(flac)
            and rec.get("flac_size") == st.st_size
        )
        checksum = str(rec.get("flac_checksum") or "") if reusable else ""
        if not checksum and deep_verify and cancel_event is not None:
            checksum = compute_sha256_cancellable(flac, cancel_event) or ""
        return {
            "source_kind": "wav",
            "flac_path": str(flac),
            "flac_size": st.st_size,
            "flac_checksum": checksum,
            "archive_state": "ok" if checksum else "present",
        }

    def _decorate_archive(records: list[dict[str, object]]) -> None:
        for rec in records:
            rec.update(_archive_fields(rec))

    def _flush_pending(include_moved: bool = False, *, force: bool = False) -> bool:
        """Persist pending rows, preserving them in memory when SQLite fails.

        Mid-scan flushes stop retrying after the first failure so a locked or
        temporarily unavailable database cannot turn every source file into a
        repeated write attempt.  The final flush passes ``force=True`` to try
        once more before the scan summary reports the failure.
        """
        nonlocal records_to_upsert, db_write_failed
        if not records_to_upsert:
            return True
        if db_write_failed and not force:
            return False
        if include_moved:
            batch = records_to_upsert
            records_to_upsert = []
        else:
            moved_paths = {
                str(rec.get("wav_path") or "")
                for rec in records_to_upsert
                if rec.get("status") == "moved"
            }
            held: list[dict[str, object]] = []
            batch = []
            for rec in records_to_upsert:
                prev = str(rec.get("previous_wav_path") or "")
                if rec.get("status") == "moved" or (prev and prev in moved_paths):
                    held.append(rec)
                else:
                    batch.append(rec)
            records_to_upsert = held
        if not batch:
            return True
        try:
            _decorate_archive(batch)
            db.batch_upsert(batch)
        except Exception:
            db_write_failed = True
            summary["db_errors"] += 1
            # Put the unwritten rows back so the final flush can retry them.
            records_to_upsert = batch + records_to_upsert
            logger.exception(
                "Could not flush %d scan result(s) to SQLite; will retry",
                len(batch),
            )
            return False
        db_write_failed = False
        return True

    def _pending_record_for_cancelled_item(
        item: dict[str, object],
    ) -> dict[str, object]:
        existing = item.get("existing")
        existing = existing if isinstance(existing, dict) else {}
        mp3_path = item["mp3_path"]
        same_mp3_path = bool(
            existing
            and existing.get("mp3_path")
            and str(existing.get("mp3_path")) == str(mp3_path)
        )
        profile = str(existing.get("encode_profile") or "").strip()
        preset = str(existing.get("preset_name") or "").strip()
        is_cloud = bool(item["is_cloud"])
        st = item["stat"]
        return {
            "wav_path": item["wav_key"],
            "rel_key": item["rel_key"],
            "mp3_path": str(mp3_path),
            "wav_size": st.st_size,
            "wav_mtime_ns": st.st_mtime_ns,
            "wav_checksum": item["wav_checksum"],
            "mp3_size": existing.get("mp3_size") if same_mp3_path else None,
            "mp3_checksum": (
                str(existing.get("mp3_checksum") or "") if same_mp3_path else ""
            ),
            "encode_profile": profile or encode_profile,
            "preset_name": preset or preset_name,
            "status": "pending",
            "availability": item["availability"],
            "file_state": "cloud_only" if is_cloud else "new",
            "previous_wav_path": "",
            "old_mp3_path": "",
            "set_id": str(existing.get("set_id") or ""),
            "meta_summary": str(existing.get("meta_summary") or ""),
            "notes": "Scan cancelled before MP3 verification",
            "last_error": None,
            "updated_at": db.now_iso(),
        }

    try:
        is_partial = target_files is not None
        if target_files is not None:
            wav_files = [p.resolve() for p in target_files]
        elif source_path.is_file():
            wav_files = [source_path.resolve()]
            is_partial = True
        else:
            wav_files = find_source_files(source_path, logger, cancel_event)

        if cancel_event is not None and cancel_event.is_set():
            logger.warning("Scan cancelled by user.")
            return summary

        destinations = build_output_destinations(
            wav_files, source_path, output_path, options
        )
        if ui_queue is not None:
            ui_queue.put(("init_progress", max(len(wav_files), 1)))

        mp3_roots = [output_path] if output_path is not None else []
        mp3_roots.append(source_path.parent if source_path.is_file() else source_path)
        mp3_size_index = _build_mp3_size_index(
            mp3_roots, logger, cancel_event, (options.output_extension,)
        )
        mp3_hash_cache: dict[Path, str] = {}

        existing_map = db.get_records_map()
        active_wav_paths = {str(p) for p in wav_files}
        now_iso = db.now_iso()

        # WAV -> FLAC promotion: a source WAV may already have been replaced by
        # its verified sibling FLAC (for example after an earlier converter run
        # or an external archival tool).  Move the in-memory record to the FLAC
        # key so the normal scan updates it instead of creating a duplicate.
        stale_old_keys: list[str] = []
        if not is_partial:
            for old_key in list(existing_map):
                if old_key in active_wav_paths:
                    continue
                old_path = Path(old_key)
                if old_path.suffix.lower() != ".wav":
                    continue
                flac_path = old_path.with_suffix(".flac")
                if str(flac_path) not in active_wav_paths:
                    continue
                promoted = dict(existing_map[old_key])
                promoted["previous_wav_path"] = old_key
                promoted["source_kind"] = "flac"
                promoted["flac_path"] = str(flac_path)
                existing_map[str(flac_path)] = promoted
                del existing_map[old_key]
                stale_old_keys.append(old_key)

        if not is_partial:
            for wav_str, rec in existing_map.items():
                if wav_str in active_wav_paths:
                    continue
                try:
                    if not Path(wav_str).is_relative_to(source_path):
                        continue
                except ValueError:
                    continue
                missing_candidates[wav_str] = rec
                rec_sum = str(rec.get("wav_checksum") or "")
                rec_size = int(rec.get("wav_size") or 0)
                if rec_sum and rec.get("status") != "moved":
                    missing_by_sig.setdefault((rec_size, rec_sum), []).append(rec)

        records_to_upsert.clear()
        total = len(wav_files)

        for idx, wav_path in enumerate(wav_files, start=1):
            if cancel_event is not None and cancel_event.is_set():
                logger.warning("Scan cancelled by user.")
                return summary

            wav_key = str(wav_path)
            existing = existing_map.get(wav_key)
            rel_key = (
                str(existing["rel_key"])
                if existing and is_partial and existing.get("rel_key")
                else safe_rel_key(wav_path, source_path)
            )
            default_dest = destinations[idx - 1]
            mp3_path = default_dest
            if (
                existing
                and is_partial
                and options.naming_mode == "source"
                and existing.get("mp3_path")
                and Path(str(existing["mp3_path"])) == default_dest
            ):
                mp3_path = Path(str(existing["mp3_path"]))

            if ui_queue is not None:
                ui_queue.put(("current", f"Scanning [{idx}/{total}] {rel_key}"))

            try:
                st = wav_path.stat()
            except FileNotFoundError:
                if existing is not None:
                    records_to_upsert.append(
                        {
                            **existing,
                            "status": "missing",
                            "availability": "missing",
                            "file_state": "missing",
                            "notes": "Source WAV file not found on disk",
                            "updated_at": now_iso,
                        }
                    )
                    summary["missing"] += 1
                continue
            except OSError as exc:
                logger.warning("Failed to stat %s during scan: %s", wav_path, exc)
                records_to_upsert.append(
                    {
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": 0,
                        "wav_mtime_ns": 0,
                        "wav_checksum": str((existing or {}).get("wav_checksum") or ""),
                        "mp3_size": None,
                        "mp3_checksum": str((existing or {}).get("mp3_checksum") or ""),
                        "encode_profile": encode_profile,
                        "preset_name": preset_name,
                        "status": "failed",
                        "availability": "local",
                        "file_state": "inaccessible",
                        "previous_wav_path": "",
                        "old_mp3_path": "",
                        "set_id": str((existing or {}).get("set_id") or ""),
                        "meta_summary": str((existing or {}).get("meta_summary") or ""),
                        "notes": f"Inaccessible: {exc}",
                        "last_error": str(exc),
                        "updated_at": now_iso,
                    }
                )
                summary["indexed"] += 1
                if ui_queue is not None:
                    ui_queue.put(("scan_progress", idx / max(total, 1)))
                continue

            is_cloud = is_cloud_only_stat(st)
            availability = "cloud_only" if is_cloud else "local"
            if is_cloud:
                summary["cloud_only"] += 1

            old_wav_sum = str((existing or {}).get("wav_checksum") or "")
            wav_checksum = ""
            if is_cloud:
                if (
                    existing is not None
                    and existing.get("wav_size") == st.st_size
                    and existing.get("wav_mtime_ns") == st.st_mtime_ns
                    and old_wav_sum
                ):
                    wav_checksum = old_wav_sum
            else:
                can_reuse_hash = (
                    not deep_verify
                    and existing is not None
                    and existing.get("status") != "moved"
                    and existing.get("wav_size") == st.st_size
                    and existing.get("wav_mtime_ns") == st.st_mtime_ns
                    and bool(old_wav_sum)
                )
                if can_reuse_hash:
                    wav_checksum = old_wav_sum
                else:
                    def _on_hash_progress(
                        fraction: float, file_idx: int = idx
                    ) -> None:
                        if ui_queue is not None:
                            ui_queue.put(
                                (
                                    "scan_progress",
                                    (file_idx - 1 + fraction) / max(total, 1),
                                )
                            )

                    try:
                        digest = compute_sha256_cancellable(
                            wav_path, cancel_event, _on_hash_progress
                        )
                    except OSError as exc:
                        logger.warning("Failed hashing %s: %s", wav_path, exc)
                        digest = None
                    if cancel_event is not None and cancel_event.is_set():
                        logger.warning("Scan cancelled by user.")
                        return summary
                    wav_checksum = digest or ""

            if existing is not None and existing.get("status") not in ("moved", "missing"):
                wav_altered = bool(
                    wav_checksum and old_wav_sum and wav_checksum != old_wav_sum
                )
                mp3_size, mp3_sum, mp3_state, found_mp3_str, mp3_note = (
                    _inspect_mp3_for_record(
                        mp3_path,
                        existing,
                        mp3_size_index,
                        mp3_hash_cache,
                        deep_verify,
                        cancel_event,
                    )
                )

                old_status = str(existing.get("status") or "pending")
                old_profile = str(existing.get("encode_profile") or encode_profile)
                old_preset = str(existing.get("preset_name") or preset_name)
                old_recorded_mp3_sum = str(existing.get("mp3_checksum") or "")
                old_error = existing.get("last_error")
                old_mp3_path_val = str(existing.get("old_mp3_path") or "")
                file_state = str(existing.get("file_state") or "ok")
                notes = str(existing.get("notes") or "")
                status = old_status
                keep_rename_link = bool(
                    old_mp3_path_val
                    and file_state in ("renamed_wav_only", "renamed_mp3_elsewhere")
                    and Path(old_mp3_path_val).exists()
                )

                if wav_altered:
                    summary["altered"] += 1
                    status = "pending"
                    file_state = "altered"
                    notes = (
                        f"WAV modified (SHA-256 changed: {old_wav_sum[:8]} -> "
                        f"{wav_checksum[:8]})"
                    )
                    old_error = None
                    old_mp3_path_val = ""
                elif mp3_state == "altered":
                    summary["altered"] += 1
                    file_state = "mp3_altered"
                    notes = mp3_note
                    old_mp3_path_val = ""
                    if old_status == "skipped":
                        status = "converted"
                elif mp3_state == "renamed":
                    summary["renamed"] += 1
                    status = "pending"
                    file_state = "mp3_renamed"
                    old_mp3_path_val = found_mp3_str
                    notes = mp3_note
                elif mp3_state == "missing":
                    status = "pending"
                    file_state = "mp3_missing"
                    notes = mp3_note
                    if not (old_mp3_path_val and Path(old_mp3_path_val).exists()):
                        old_mp3_path_val = ""
                elif mp3_state in ("ok", "cloud_only"):
                    old_mp3_path_val = ""
                    if old_status in ("pending", "missing") or old_profile == "external":
                        # Bug Fix #3: If a previously pending record without any
                        # recorded MP3 checksum suddenly has an output file on disk
                        # (or an external MP3's mtime changed), treat it as external
                        # and evaluate mtime parity.
                        is_external_mp3 = (
                            old_profile == "external" or not old_recorded_mp3_sum
                        )
                        if is_external_mp3:
                            old_profile = "external"
                            old_preset = "(Pre-existing)"
                        if is_external_mp3 and not mp3_is_at_least_as_new(
                            mp3_path, st.st_mtime_ns
                        ):
                            status = "pending"
                            file_state = "cloud_only" if is_cloud else "new"
                            notes = (
                                "Pre-existing MP3 is older than the WAV; "
                                "re-conversion recommended"
                            )
                        else:
                            status = "skipped"
                            file_state = "cloud_only" if is_cloud else "ok"
                            notes = (
                                "Cloud-only WAV; output MP3 exists"
                                if is_cloud
                                else "Existing MP3 detected"
                            )
                    elif old_status == "failed":
                        status = "failed"
                        file_state = "cloud_only" if is_cloud else "inaccessible"
                    else:
                        status = old_status
                        if is_cloud:
                            file_state = "cloud_only"
                            notes = "Cloud-only (OneDrive placeholder); MP3 present"
                        elif file_state in (
                            "altered",
                            "missing",
                            "mp3_missing",
                            "mp3_altered",
                            "mp3_renamed",
                            "cloud_only",
                        ):
                            file_state = "ok"
                            notes = "Verified local WAV & MP3"
                else:
                    # mp3_state == "none"
                    if keep_rename_link:
                        status = "pending"
                    else:
                        old_mp3_path_val = ""
                        if old_status == "failed":
                            status = "failed"
                        else:
                            status = "pending"
                            file_state = "cloud_only" if is_cloud else "new"
                            if is_cloud:
                                notes = (
                                    "Cloud-only (OneDrive placeholder; not downloaded)"
                                )
                            elif notes.startswith("Renamed"):
                                notes = "Renamed source; previous MP3 no longer present"
                            else:
                                notes = ""

                records_to_upsert.append(
                    {
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": st.st_size,
                        "wav_mtime_ns": st.st_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": mp3_size,
                        "mp3_checksum": mp3_sum,
                        "encode_profile": old_profile,
                        "preset_name": old_preset,
                        "status": status,
                        "availability": availability,
                        "file_state": file_state,
                        "previous_wav_path": str(
                            existing.get("previous_wav_path") or ""
                        ),
                        "old_mp3_path": old_mp3_path_val,
                        "set_id": str(existing.get("set_id") or ""),
                        "meta_summary": str(existing.get("meta_summary") or ""),
                        "notes": notes,
                        "last_error": old_error,
                        "updated_at": now_iso,
                    }
                )
            else:
                new_path_items.append(
                    {
                        "wav_path": wav_path,
                        "wav_key": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": mp3_path,
                        "stat": st,
                        "is_cloud": is_cloud,
                        "availability": availability,
                        "wav_checksum": wav_checksum,
                        "existing": existing,
                    }
                )

            summary["indexed"] += 1
            if len(records_to_upsert) >= 25 and not db_write_failed:
                _flush_pending()
            if ui_queue is not None:
                ui_queue.put(("scan_progress", idx / max(total, 1)))

        # Match newly appearing paths against missing DB entries by (wav_size, wav_checksum)
        for item in new_path_items:
            if cancel_event is not None and cancel_event.is_set():
                logger.warning("Scan cancelled by user during rename detection.")
                break
            wav_path = item["wav_path"]
            wav_key = item["wav_key"]
            rel_key = item["rel_key"]
            mp3_path = item["mp3_path"]
            st = item["stat"]
            is_cloud = item["is_cloud"]
            availability = item["availability"]
            wav_checksum = item["wav_checksum"]
            existing = item["existing"]

            matched_old: dict[str, object] | None = None
            sig = (st.st_size, wav_checksum)
            if wav_checksum and sig in missing_by_sig and missing_by_sig[sig]:
                matched_old = _choose_best_missing_match(wav_path, missing_by_sig[sig])
                missing_candidates.pop(str(matched_old["wav_path"]), None)

            if matched_old is not None:
                summary["renamed"] += 1
                old_rel = str(matched_old["rel_key"])
                old_mp3_expected = Path(str(matched_old["mp3_path"]))
                old_mp3_sum = str(matched_old.get("mp3_checksum") or "")
                old_mp3_size = matched_old.get("mp3_size")
                old_status = str(matched_old.get("status") or "pending")
                old_profile = str(matched_old.get("encode_profile") or encode_profile)
                old_preset = str(matched_old.get("preset_name") or preset_name)

                records_to_upsert.append(
                    {
                        **matched_old,
                        "status": "moved",
                        "availability": "missing",
                        "file_state": "renamed_away",
                        "notes": f"Renamed/moved to: {rel_key}",
                        "updated_at": now_iso,
                    }
                )

                mp3_size, mp3_sum, mp3_state, _, _ = _inspect_mp3_for_record(
                    mp3_path,
                    None,
                    mp3_size_index,
                    mp3_hash_cache,
                    deep_verify=False,
                    cancel_event=cancel_event,
                )
                new_status = "pending"
                file_state = "renamed"
                old_mp3_path_val = ""
                note_msg = f"Renamed from {old_rel}"

                if mp3_state in ("ok", "cloud_only"):
                    if old_mp3_sum and mp3_sum and old_mp3_sum == mp3_sum:
                        new_status = "converted" if old_status == "converted" else "skipped"
                        file_state = "renamed_pair"
                        note_msg = f"Renamed from {old_rel}; corresponding MP3 also renamed"
                    elif mp3_state == "cloud_only" and old_mp3_size == mp3_size:
                        new_status = "converted" if old_status == "converted" else "skipped"
                        file_state = "renamed_pair"
                        note_msg = f"Renamed from {old_rel}; MP3 at new path (cloud-only)"
                    else:
                        new_status = "skipped"
                        file_state = "renamed_pair"
                        note_msg = f"Renamed from {old_rel}; MP3 present at new path"
                else:
                    old_mp3_still_matches = False
                    if old_mp3_expected.exists():
                        try:
                            old_st = old_mp3_expected.stat()
                            if old_st.st_size > 0 and not is_cloud_only_stat(old_st):
                                old_hash = mp3_hash_cache.get(old_mp3_expected)
                                if old_hash is None:
                                    old_hash = (
                                        compute_sha256_cancellable(
                                            old_mp3_expected, cancel_event
                                        )
                                        or ""
                                    )
                                    if old_hash:
                                        mp3_hash_cache[old_mp3_expected] = old_hash
                                if (old_mp3_sum and old_hash == old_mp3_sum) or (
                                    not old_mp3_sum and old_mp3_size == old_st.st_size
                                ):
                                    old_mp3_still_matches = True
                            elif old_st.st_size > 0 and old_mp3_size == old_st.st_size:
                                old_mp3_still_matches = True
                        except OSError as exc:
                            logger.debug(
                                "Could not inspect old MP3 %s during rename detection: %s",
                                old_mp3_expected,
                                exc,
                            )

                    if old_mp3_still_matches:
                        file_state = "renamed_wav_only"
                        old_mp3_path_val = str(old_mp3_expected)
                        note_msg = (
                            f"Renamed from {old_rel}; old MP3 still at "
                            f"{old_mp3_expected.name}"
                        )
                    else:
                        elsewhere = _find_matching_mp3_by_checksum(
                            old_mp3_sum,
                            int(old_mp3_size) if old_mp3_size is not None else None,
                            mp3_size_index,
                            mp3_hash_cache,
                            exclude_paths={mp3_path},
                            cancel_event=cancel_event,
                        )
                        if elsewhere is not None:
                            file_state = "renamed_mp3_elsewhere"
                            old_mp3_path_val = str(elsewhere)
                            note_msg = (
                                f"Renamed from {old_rel}; matching MP3 found at "
                                f"{elsewhere.name}"
                            )
                        elif old_status in ("converted", "skipped"):
                            note_msg = f"Renamed from {old_rel}; old MP3 missing"

                if cancel_event is not None and cancel_event.is_set():
                    if old_mp3_expected.exists():
                        file_state = "renamed_wav_only"
                        old_mp3_path_val = str(old_mp3_expected)
                        note_msg = (
                            f"Renamed from {old_rel}; MP3 verification "
                            "interrupted by cancellation"
                        )
                    else:
                        file_state = "renamed"
                        old_mp3_path_val = ""
                        note_msg = f"Renamed from {old_rel}; MP3 check cancelled"

                records_to_upsert.append(
                    {
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": st.st_size,
                        "wav_mtime_ns": st.st_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": mp3_size,
                        "mp3_checksum": mp3_sum,
                        "encode_profile": old_profile,
                        "preset_name": old_preset,
                        "status": new_status,
                        "availability": availability,
                        "file_state": file_state,
                        "previous_wav_path": str(matched_old["wav_path"]),
                        "old_mp3_path": old_mp3_path_val,
                        "set_id": str(matched_old.get("set_id") or ""),
                        "meta_summary": str(matched_old.get("meta_summary") or ""),
                        "notes": note_msg,
                        "last_error": None,
                        "updated_at": now_iso,
                    }
                )
            else:
                mp3_size, mp3_sum, mp3_state, _, _ = _inspect_mp3_for_record(
                    mp3_path,
                    existing,
                    mp3_size_index,
                    mp3_hash_cache,
                    deep_verify=False,
                    cancel_event=cancel_event,
                )
                if existing is not None and str(
                    existing.get("encode_profile") or ""
                ).strip():
                    record_profile = str(existing["encode_profile"])
                    record_preset = str(existing.get("preset_name") or preset_name)
                elif mp3_state in ("ok", "cloud_only"):
                    record_profile = "external"
                    record_preset = "(Pre-existing)"
                else:
                    record_profile = encode_profile
                    record_preset = preset_name

                if mp3_state in ("ok", "cloud_only"):
                    mp3_fresh = mp3_is_at_least_as_new(mp3_path, st.st_mtime_ns)
                    if mp3_state == "cloud_only" or mp3_fresh:
                        status = "skipped"
                        file_state = "cloud_only" if is_cloud else "ok"
                        notes = (
                            "Cloud-only WAV; pre-existing MP3 present"
                            if is_cloud
                            else "Pre-existing MP3 detected"
                        )
                    else:
                        status = "pending"
                        file_state = "cloud_only" if is_cloud else "new"
                        notes = (
                            "Pre-existing MP3 is older than the WAV; "
                            "re-conversion recommended"
                        )
                else:
                    status = "pending"
                    file_state = "cloud_only" if is_cloud else "new"
                    notes = (
                        "Cloud-only (OneDrive placeholder; not downloaded)"
                        if is_cloud
                        else ""
                    )

                records_to_upsert.append(
                    {
                        "wav_path": wav_key,
                        "rel_key": rel_key,
                        "mp3_path": str(mp3_path),
                        "wav_size": st.st_size,
                        "wav_mtime_ns": st.st_mtime_ns,
                        "wav_checksum": wav_checksum,
                        "mp3_size": mp3_size,
                        "mp3_checksum": mp3_sum,
                        "encode_profile": record_profile,
                        "preset_name": record_preset,
                        "status": status,
                        "availability": availability,
                        "file_state": file_state,
                        "previous_wav_path": "",
                        "old_mp3_path": "",
                        "set_id": str((existing or {}).get("set_id") or ""),
                        "meta_summary": str((existing or {}).get("meta_summary") or ""),
                        "notes": notes,
                        "last_error": None,
                        "updated_at": now_iso,
                    }
                )

            processed_new_keys.add(str(wav_key))
            if len(records_to_upsert) >= 25 and not db_write_failed:
                _flush_pending()

        for wav_str, miss_rec in missing_candidates.items():
            if cancel_event is not None and cancel_event.is_set():
                logger.warning("Scan cancelled by user while marking missing files.")
                break
            if miss_rec.get("status") == "moved":
                continue
            summary["missing"] += 1
            records_to_upsert.append(
                {
                    **miss_rec,
                    "status": "missing",
                    "availability": "missing",
                    "file_state": "missing",
                    "notes": "Source WAV file not found on disk (deleted or moved)",
                    "updated_at": now_iso,
                }
            )

        if stale_old_keys and not (cancel_event is not None and cancel_event.is_set()):
            try:
                db.delete_records(stale_old_keys)
            except Exception:
                summary["db_errors"] += 1
                logger.exception(
                    "Could not delete %d stale index row(s) during scan",
                    len(stale_old_keys),
                )
        _flush_pending(include_moved=True, force=True)
        logger.info(
            "Scan complete | indexed=%d cloud_only=%d altered=%d renamed=%d missing=%d "
            "db_errors=%d",
            summary["indexed"],
            summary["cloud_only"],
            summary["altered"],
            summary["renamed"],
            summary["missing"],
            summary["db_errors"],
        )
        if summary["db_errors"]:
            logger.error(
                "Scan recorded %d SQLite write failure(s); records were retried, "
                "but rescan if the index looks stale.",
                summary["db_errors"],
            )
    finally:
        for item in new_path_items:
            if str(item["wav_key"]) in processed_new_keys:
                continue
            checksum = str(item.get("wav_checksum") or "")
            sig = (int(item["stat"].st_size), checksum)
            if cancel_event is not None and cancel_event.is_set() and not checksum:
                continue
            still_possible_rename = bool(
                checksum
                and any(
                    str(cand["wav_path"]) in missing_candidates
                    for cand in missing_by_sig.get(sig, [])
                )
            )
            if still_possible_rename:
                continue
            records_to_upsert.append(_pending_record_for_cancelled_item(item))
        if not _flush_pending(include_moved=False, force=db_write_failed):
            # A failed final flush may have left moved rows behind; make one
            # last attempt that includes them before the scan summary is sent.
            _flush_pending(include_moved=True, force=True)
        if ui_queue is not None:
            ui_queue.put(("scan_done", summary))

    return summary
