"""Safe copy, SHA-256 verification, deletion, and public testimony expiration."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from datetime import date, datetime
import logging
from pathlib import Path
import re
import shutil
import threading

from chapelsound.db import LectureIndexDB
from chapelsound.fs_utils import compute_sha256_cancellable
from chapelsound.namer.models import (
    ExecutionResult,
    ExpiryResult,
    FileActionOutcome,
    NamerConfig,
    PlannedFile,
)
from chapelsound.namer.naming import MONTH_NAME_TO_NUM

_TESTIMONY_FILE_RE = re.compile(
    r"^([A-Za-z]{3})(\d{2})_Testimony_.+\.wav$", re.IGNORECASE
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


def execute_plan(
    rows: list[PlannedFile],
    config: NamerConfig,
    *,
    delete_copied_sources: bool = False,
    db: LectureIndexDB | None = None,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    logger: logging.Logger | None = None,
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

        if progress_callback is not None:
            progress_callback(idx, total, row.old_name)

        if row.rec_type == "D":
            if row.delete_unused:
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

            if db is not None:
                db.unmark_namer_unused(row.source_key)

            src_deleted = False
            if delete_copied_sources and len(actual_dests) == len(target_paths):
                row.source_path.unlink()
                src_deleted = True
                deleted_count += 1
                if logger:
                    logger.info("Auto Namer deleted verified source: %s", row.source_path)

            copied_count += 1
            outcomes.append(
                FileActionOutcome(
                    source_path=row.source_path,
                    rec_type=row.rec_type,
                    action="copied",
                    destinations=tuple(actual_dests),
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


def expire_public_testimonies(
    testimony_dir: Path | None,
    archive_dir: Path | None,
    days: int,
    today: date | None = None,
    logger: logging.Logger | None = None,
) -> ExpiryResult:
    """Delete public testimonies older than ``days`` iff an archive copy exists."""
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

        archive_copy = archive_dir / entry.name
        if not archive_copy.is_file():
            skipped_no_archive.append(entry)
            if logger:
                logger.warning(
                    "Skipping public testimony expiry for %s (no archive copy at %s)",
                    entry,
                    archive_copy,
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
    )
