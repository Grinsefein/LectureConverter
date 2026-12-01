"""Lightweight source-change detection for the background index monitor."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from chapelsound.db import LectureIndexDB
from chapelsound.fs_utils import find_source_files, is_cloud_only_stat


def _source_files(
    source_path: Path,
    logger: logging.Logger,
    cancel_event: threading.Event | None,
) -> list[Path]:
    if source_path.is_file():
        return [source_path]
    if source_path.is_dir():
        return find_source_files(source_path, logger, cancel_event)
    return []


def detect_source_index_changes(
    source_path: Path,
    db: LectureIndexDB,
    logger: logging.Logger,
    cancel_event: threading.Event | None = None,
) -> list[str]:
    """Return lightweight reasons why ``source_path`` needs an index scan.

    Only metadata is compared here; hashing happens in the normal scan worker.
    An empty list means the index is already in sync with the source tree.
    """
    if cancel_event is not None and cancel_event.is_set():
        return []

    try:
        root = source_path.resolve()
    except (OSError, RuntimeError) as exc:
        logger.warning("Cannot resolve source path %s: %s", source_path, exc)
        return [f"inaccessible:{source_path}"]

    try:
        files = _source_files(root, logger, cancel_event)
    except (OSError, RuntimeError) as exc:
        logger.warning("Cannot enumerate source path %s: %s", root, exc)
        return [f"inaccessible:{root}"]
    if cancel_event is not None and cancel_event.is_set():
        return []

    records = db.get_records_map()
    reasons: list[str] = []
    seen: set[str] = set()

    for path in files:
        if cancel_event is not None and cancel_event.is_set():
            return []
        try:
            resolved = path.resolve()
            st = resolved.stat()
        except (OSError, RuntimeError) as exc:
            logger.debug("Skipping inaccessible source file %s: %s", path, exc)
            continue
        key = str(resolved)
        seen.add(key)
        record = records.get(key)
        if record is None:
            reasons.append(f"new:{key}")
            continue
        if str(record.get("status") or "") in ("missing", "moved"):
            reasons.append(f"restored:{key}")
            continue
        if (
            record.get("wav_size") != st.st_size
            or record.get("wav_mtime_ns") != st.st_mtime_ns
        ):
            reasons.append(f"changed:{key}")
        elif not str(record.get("wav_checksum") or "") and not is_cloud_only_stat(st):
            reasons.append(f"unhashed:{key}")

    for key, record in records.items():
        if key in seen:
            continue
        if str(record.get("status") or "") in ("missing", "moved"):
            continue
        try:
            path = Path(key)
            if path.is_relative_to(root) and not path.exists():
                reasons.append(f"missing:{key}")
        except (OSError, RuntimeError, ValueError) as exc:
            logger.debug("Could not check indexed path %s: %s", key, exc)
            continue

    return reasons
