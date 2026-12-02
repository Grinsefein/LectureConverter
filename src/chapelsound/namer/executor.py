"""Safe copy, SHA-256 verification, deletion, and public testimony expiration."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from datetime import date, datetime
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading

from chapelsound.archive import run_archive
from chapelsound.autotag import metadata_from_planned_file
from chapelsound.db import LectureIndexDB
from chapelsound.ffmpeg_runner import (
    build_ffmpeg_command,
    probe_audio_duration,
    run_ffmpeg_cancellable,
)
from chapelsound.fs_utils import compute_sha256_cancellable
from chapelsound.metadata import write_audio_metadata
from chapelsound.models import AudioMetadata, ConversionOptions
from chapelsound.namer.models import (
    ExecutionResult,
    ExpiryResult,
    FileActionOutcome,
    NamerConfig,
    PlannedFile,
)
from chapelsound.namer.naming import MONTH_NAME_TO_NUM

_TESTIMONY_FILE_RE = re.compile(
    r"^([A-Za-z]{3})(\d{2})_Testimony_.+\.(wav|flac|mp3)$", re.IGNORECASE
)


def resolve_unique_destination(target: Path, reserved: set[str] | None = None) -> Path:
    """Return a non-colliding path, appending `` (2)``, `` (3)``, etc. if needed."""
    active_reserved = reserved if reserved is not None else set()
    candidate = target
    counter = 2
    while candidate.exists() or str(candidate).lower() in active_reserved:
        candidate = target.with_name(f"{target.stem} ({counter}){target.suffix}")
        counter += 1
    active_reserved.add(str(candidate).lower())
    return candidate


def copy_and_verify(
    src: Path,
    dest: Path,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Copy ``src`` to ``dest`` without overwriting and verify size + SHA-256."""
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled")

    dest.parent.mkdir(parents=True, exist_ok=True)
    src_size = src.stat().st_size
    src_hash = compute_sha256_cancellable(src, cancel_event=cancel_event)
    if src_hash is None:
        raise InterruptedError("Cancelled during source hashing")

    tmp_dest = dest.with_name(f".{dest.name}.tmp")
    counter = 1
    while tmp_dest.exists():
        tmp_dest = dest.with_name(f".{dest.name}.{counter}.tmp")
        counter += 1

    try:
        shutil.copy2(src, tmp_dest)
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled after copy")

        copied_size = tmp_dest.stat().st_size
        if copied_size != src_size:
            raise OSError(
                f"Size mismatch after copying {src.name}: {copied_size} != {src_size}"
            )
        copied_hash = compute_sha256_cancellable(tmp_dest, cancel_event=cancel_event)
        if copied_hash is None:
            raise InterruptedError("Cancelled during destination verification")
        if copied_hash != src_hash:
            raise OSError(
                f"SHA-256 mismatch after copying {src.name}: {copied_hash} != {src_hash}"
            )
        if dest.exists():
            dest = resolve_unique_destination(dest)
        tmp_dest.replace(dest)
        return dest
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_dest.exists():
                tmp_dest.unlink()
        raise


def _relative_target(edited_rel_path: str) -> Path:
    parts = [p for p in re.split(r"[\\/]+", edited_rel_path.strip()) if p and p not in (".", "..")]
    if not parts:
        raise ValueError("Destination relative path is empty.")
    return Path(*parts)


def archive_copied_destination(
    dest: Path,
    options: ConversionOptions,
    *,
    cancel_event: threading.Event | None = None,
    logger: logging.Logger | None = None,
    metadata: AudioMetadata | None = None,
) -> list[Path]:
    """Turn a copied WAV into a verified FLAC + lossy pair.

    Returns the surviving output paths.  Raises on any encode or verification
    failure so the caller keeps the source WAV and reports the row as failed.
    """
    if (
        dest.suffix.lower() != ".wav"
        or not options.keep_flac
        or options.output_format == "flac"
    ):
        return []
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled")

    lossy = dest.with_suffix(options.output_extension)
    flac = dest.with_suffix(".flac")
    tmp_lossy = lossy.with_name(
        f".{lossy.stem}.{os.getpid()}_{threading.get_ident()}.tmp{lossy.suffix}"
    )
    creation_flags = 0x08000000 if os.name == "nt" else 0
    cmd = build_ffmpeg_command(dest, tmp_lossy, options)
    duration = probe_audio_duration(dest, options.ffmpeg_exe, cancel_event)
    try:
        returncode, stderr_text, was_cancelled = run_ffmpeg_cancellable(
            cmd,
            creation_flags,
            cancel_event or threading.Event(),
            total_duration=duration,
            progress_callback=None,
        )
        if was_cancelled:
            raise InterruptedError("Cancelled")
        if returncode != 0 or not tmp_lossy.is_file():
            reason = (stderr_text or f"ffmpeg exited with code {returncode}").splitlines()[-1]
            raise OSError(f"Could not encode {lossy.name}: {reason}")

        if metadata is not None:
            try:
                write_audio_metadata(tmp_lossy, metadata)
            except Exception as exc:
                if logger:
                    logger.warning("Could not tag %s: %s", lossy.name, exc)

        tmp_lossy.replace(lossy)
        result = run_archive(
            dest,
            lossy,
            flac,
            options,
            logger=logger,
            cancel_event=cancel_event,
            metadata=metadata,
            delete_source=True,
        )
        if not result.ok:
            with contextlib.suppress(OSError):
                lossy.unlink()
            raise OSError(f"Archive verification failed for {dest.name}: {result.notes}")
        return [lossy, flac]
    finally:
        with contextlib.suppress(OSError):
            if tmp_lossy.exists():
                tmp_lossy.unlink()


def execute_plan(
    rows: list[PlannedFile],
    config: NamerConfig,
    *,
    delete_copied_sources: bool = False,
    db: LectureIndexDB | None = None,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    logger: logging.Logger | None = None,
    archive_options: ConversionOptions | None = None,
) -> ExecutionResult:
    """Execute verified copies, unused persistence, and safe source deletions."""
    outcomes: list[FileActionOutcome] = []
    reserved: set[str] = set()
    copied_count = 0
    deleted_count = 0
    unused_count = 0
    error_count = 0
    cancelled = False
    total = len(rows)

    for idx, row in enumerate(rows):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        def _stage(label: str, idx: int = idx) -> None:
            if progress_callback is not None:
                progress_callback(idx, total, label)

        if row.needs_editing:
            _stage(f"Needs editing (skipped): {row.old_name}")
            outcomes.append(
                FileActionOutcome(
                    source_path=row.source_path,
                    rec_type=row.rec_type,
                    action="needs_editing",
                )
            )
            if logger:
                logger.info(
                    "Auto Namer skipped %s because it is marked for editing",
                    row.source_path,
                )
            continue

        if row.rec_type == "D":
            if row.delete_unused:
                _stage(f"Delete marked file: {row.old_name}")
                try:
                    if row.source_path.exists():
                        row.source_path.unlink()
                    if db is not None:
                        db.unmark_namer_unused(row.source_key)
                    deleted_count += 1
                    outcomes.append(
                        FileActionOutcome(
                            source_path=row.source_path,
                            rec_type="D",
                            action="deleted_unused",
                            source_deleted=True,
                        )
                    )
                    if logger:
                        logger.info("Auto Namer deleted marked file: %s", row.source_path)
                except Exception as exc:
                    error_count += 1
                    outcomes.append(
                        FileActionOutcome(
                            source_path=row.source_path,
                            rec_type="D",
                            action="failed",
                            error=str(exc),
                        )
                    )
                    if logger:
                        logger.error(
                            "Auto Namer failed deleting %s: %s", row.source_path, exc
                        )
            else:
                _stage(f"Mark unused: {row.old_name}")
                try:
                    if db is not None:
                        db.mark_namer_unused(row.source_key)
                    unused_count += 1
                    outcomes.append(
                        FileActionOutcome(
                            source_path=row.source_path,
                            rec_type="D",
                            action="unused",
                        )
                    )
                except Exception as exc:
                    error_count += 1
                    outcomes.append(
                        FileActionOutcome(
                            source_path=row.source_path,
                            rec_type="D",
                            action="failed",
                            error=str(exc),
                        )
                    )
                    if logger:
                        logger.error(
                            "Auto Namer failed recording unused %s: %s",
                            row.source_path,
                            exc,
                        )
            continue

        # L, S, or T
        try:
            _stage(f"1/4 Rename (copy + verify): {row.old_name}")
            rel_path = _relative_target(row.edited_rel_path)
            target_paths: list[Path] = []
            if row.rec_type in ("L", "S"):
                if config.recordings_dir is None:
                    raise ValueError("Recordings directory is not configured.")
                target_paths.append(
                    resolve_unique_destination(config.recordings_dir / rel_path, reserved)
                )
            else:
                filename = rel_path.name
                if not row.archive_immediately:
                    if config.testimony_dir is None:
                        raise ValueError("Testimony directory is not configured.")
                    target_paths.append(
                        resolve_unique_destination(
                            config.testimony_dir / filename, reserved
                        )
                    )
                if config.testimony_archive_dir is None:
                    raise ValueError("Testimony archive directory is not configured.")
                target_paths.append(
                    resolve_unique_destination(
                        config.testimony_archive_dir / filename, reserved
                    )
                )

            actual_dests: list[Path] = []
            for dest in target_paths:
                verified_dest = copy_and_verify(
                    row.source_path, dest, cancel_event=cancel_event
                )
                actual_dests.append(verified_dest)
                if logger:
                    logger.info(
                        "Auto Namer copied & verified: %s -> %s",
                        row.source_path,
                        verified_dest,
                    )

            archive_outputs: list[Path] = []
            if archive_options is not None:
                _stage(f"2/4 Convert (MP3 + FLAC): {row.old_name}")
                row_meta = metadata_from_planned_file(
                    row, archive_options.metadata_template
                )
                for dest in actual_dests:
                    archive_outputs.extend(
                        archive_copied_destination(
                            dest,
                            archive_options,
                            cancel_event=cancel_event,
                            logger=logger,
                            metadata=row_meta,
                        )
                    )
            _stage(f"3/4 Verify integrity: {row.old_name}")

            if db is not None:
                db.unmark_namer_unused(row.source_key)

            src_deleted = False
            if delete_copied_sources and len(actual_dests) == len(target_paths):
                _stage(f"4/4 Delete source: {row.old_name}")
                row.source_path.unlink()
                src_deleted = True
                deleted_count += 1
                if logger:
                    logger.info("Auto Namer deleted verified source: %s", row.source_path)

            copied_count += 1
            surviving_dests = tuple(
                d for d in actual_dests if d.exists()
            ) + tuple(archive_outputs)
            outcomes.append(
                FileActionOutcome(
                    source_path=row.source_path,
                    rec_type=row.rec_type,
                    action="copied",
                    destinations=surviving_dests,
                    source_deleted=src_deleted,
                )
            )
        except InterruptedError:
            cancelled = True
            outcomes.append(
                FileActionOutcome(
                    source_path=row.source_path,
                    rec_type=row.rec_type,
                    action="cancelled",
                    error="Cancelled",
                )
            )
            break
        except Exception as exc:
            error_count += 1
            outcomes.append(
                FileActionOutcome(
                    source_path=row.source_path,
                    rec_type=row.rec_type,
                    action="failed",
                    error=str(exc),
                )
            )
            if logger:
                logger.error("Auto Namer failed on %s: %s", row.source_path, exc)

    if progress_callback is not None:
        progress_callback(total, total, "Done" if not cancelled else "Cancelled")

    return ExecutionResult(
        outcomes=tuple(outcomes),
        copied_count=copied_count,
        deleted_count=deleted_count,
        unused_count=unused_count,
        error_count=error_count,
        cancelled=cancelled,
    )


def _infer_testimony_date(month_abbr: str, day: int, mtime_year: int, today: date) -> date | None:
    month = MONTH_NAME_TO_NUM.get(month_abbr.lower())
    if month is None:
        return None
    for year in (mtime_year, mtime_year - 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate <= today:
            return candidate
    try:
        return date(mtime_year, month, day)
    except ValueError:
        return None


_UNVERIFIED_ARCHIVE_STATES = frozenset(
    {
        "encode_failed",
        "lossless_failed",
        "lossy_failed",
        "cancelled",
        "missing",
        "inaccessible",
    }
)


def _lookup_archive_record(db: LectureIndexDB, path: Path) -> dict[str, object] | None:
    """Return the index row for ``path``, or ``None`` when it is not indexed.

    SQLite errors are intentionally propagated: testimony retention must not
    confuse an unreadable index with an unindexed archive file.
    """
    for key in (str(path), str(path.resolve())):
        record = db.get_record(key)
        if record is not None:
            return record
    return None


def _archive_copy_is_verified(
    db: LectureIndexDB | None, candidate: Path, size: int
) -> bool:
    """Check the index when it knows this archive file.

    Files outside the index fall back to the non-empty size check.  Indexed
    files must not be marked as a failed/cancelled archive, and their recorded
    size must match when one is known.
    """
    if db is None:
        return True
    record = _lookup_archive_record(db, candidate)
    if record is None:
        return True
    if str(record.get("archive_state") or "") in _UNVERIFIED_ARCHIVE_STATES:
        return False
    suffix = candidate.suffix.lower()
    if suffix == ".flac" and record.get("flac_size") not in (None, ""):
        try:
            return int(record["flac_size"]) == size
        except (TypeError, ValueError):
            return False
    if suffix == ".wav" and record.get("wav_size") not in (None, ""):
        try:
            return int(record["wav_size"]) == size
        except (TypeError, ValueError):
            return False
    return True


def _find_archive_counterpart(
    entry: Path, archive_dir: Path, db: LectureIndexDB | None = None
) -> Path | None:
    """Return a usable, verified archive copy for a public testimony, or ``None``."""
    candidates = [archive_dir / entry.name]
    if entry.suffix.lower() == ".wav":
        # Modern archives keep the verified lossless master instead of a WAV.
        candidates.append(archive_dir / entry.with_suffix(".flac").name)

    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            size = candidate.stat().st_size
        except OSError:
            continue
        if size <= 0:
            continue
        if _archive_copy_is_verified(db, candidate, size):
            return candidate
    return None


def expire_public_testimonies(
    testimony_dir: Path | None,
    archive_dir: Path | None,
    days: int,
    today: date | None = None,
    logger: logging.Logger | None = None,
    dry_run: bool = False,
    db: LectureIndexDB | None = None,
) -> ExpiryResult:
    """Delete public testimonies older than ``days`` iff an archive copy exists.

    Both ``.wav`` and the newer ``.flac`` / ``.mp3`` outputs are recognised.
    When ``db`` is supplied, indexed archive copies must also be marked as
    successfully archived (and match their recorded size).  With
    ``dry_run=True`` nothing is removed; the candidates are returned in
    ``preview_files`` instead.
    """
    if (
        testimony_dir is None
        or archive_dir is None
        or not testimony_dir.is_dir()
        or not archive_dir.is_dir()
        or days < 0
    ):
        return ExpiryResult(deleted_files=(), skipped_no_archive=(), errors=())

    ref_today = today or date.today()
    deleted: list[Path] = []
    preview: list[Path] = []
    skipped_no_archive: list[Path] = []
    errors: list[tuple[Path, str]] = []

    try:
        entries = sorted(testimony_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        if logger:
            logger.warning("Cannot scan testimony directory %s: %s", testimony_dir, exc)
        return ExpiryResult(deleted_files=(), skipped_no_archive=(), errors=[(testimony_dir, str(exc))])

    for entry in entries:
        if not entry.is_file():
            continue
        match = _TESTIMONY_FILE_RE.match(entry.name)
        if not match:
            continue
        month_abbr, day_str = match.group(1), match.group(2)
        try:
            st = entry.stat()
            mtime_year = datetime.fromtimestamp(st.st_mtime).year
        except OSError as exc:
            errors.append((entry, str(exc)))
            continue

        file_date = _infer_testimony_date(
            month_abbr, int(day_str), mtime_year, ref_today
        )
        if file_date is None:
            continue

        age_days = (ref_today - file_date).days
        if age_days <= days:
            continue

        try:
            archive_copy = _find_archive_counterpart(entry, archive_dir, db)
        except (OSError, sqlite3.Error) as exc:
            # Fail closed: an unreadable index is not proof that the archive
            # copy is safe, so the public testimony stays put.
            errors.append((entry, str(exc)))
            if logger:
                logger.error(
                    "Skipping public testimony expiry for %s; archive check failed: %s",
                    entry,
                    exc,
                )
            continue
        if archive_copy is None:
            skipped_no_archive.append(entry)
            if logger:
                logger.warning(
                    "Skipping public testimony expiry for %s (no archive copy in %s)",
                    entry,
                    archive_dir,
                )
            continue

        if dry_run:
            preview.append(entry)
            if logger:
                logger.info(
                    "Would expire public testimony (%d days old): %s (archive: %s)",
                    age_days,
                    entry,
                    archive_copy.name,
                )
            continue

        try:
            entry.unlink()
            deleted.append(entry)
            if logger:
                logger.info(
                    "Expired public testimony (%d days old): %s", age_days, entry
                )
        except OSError as exc:
            errors.append((entry, str(exc)))
            if logger:
                logger.error("Failed to expire public testimony %s: %s", entry, exc)

    return ExpiryResult(
        deleted_files=tuple(deleted),
        skipped_no_archive=tuple(skipped_no_archive),
        errors=tuple(errors),
        preview_files=tuple(preview),
    )
