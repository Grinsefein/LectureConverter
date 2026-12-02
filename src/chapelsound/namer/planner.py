"""Batch planning, classification, series/hour/number resolution, and collision checks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
import logging
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING

from chapelsound.ffmpeg_runner import probe_audio_duration
from chapelsound.fs_utils import find_wav_files
from chapelsound.namer.models import (
    HourSlot,
    NamerConfig,
    ParsedFilename,
    PlannedFile,
    RecordingType,
)
from chapelsound.namer.naming import (
    SUNDAY_SERVICE_SERIES,
    UNKNOWN_SERIES,
    build_lecture_rel_path,
    build_sunday_rel_path,
    build_testimony_filename,
    format_month_day,
    format_series_names,
    parse_recording_filename,
    week_number,
)
from chapelsound.namer.tables import (
    TestimonyMatcher,
    load_series_table,
    load_testimony_table,
)

if TYPE_CHECKING:
    from chapelsound.db import LectureIndexDB

_WEEK_FOLDER_RE = re.compile(r"^w(\d{2})\s+(.+)$")
_CROSS_WEEK_FOLDER_RE = re.compile(r"^!(.+)$")
_EXISTING_HOUR_RE = re.compile(
    r"^([A-Za-z]{3}\d{2})_hour(\d+)_", re.IGNORECASE
)
_EXISTING_SERIES_NUM_RE = re.compile(
    r"^[A-Za-z]{3}\d{2}_hour\d+_[^_]+_(\d+)", re.IGNORECASE
)
_EDITED_LECTURE_NAME_RE = re.compile(
    r"^(?P<mmdd>[A-Za-z]{3}\d{2})_hour(?P<hour>\d+)"
    r"_(?P<series>[^_\\/]+)_(?P<index>\d{1,4})"
    r"(?:_(?P<desc>.*))?\.wav$",
    re.IGNORECASE,
)


def make_source_key_from_stat(filename: str, size: int, mtime_ns: int) -> str:
    """Build deterministic key ``name|size|mtime_ns`` for ``namer_unused``."""
    return f"{filename}|{size}|{mtime_ns}"


def make_source_key(path: Path) -> str:
    st = path.stat()
    return make_source_key_from_stat(path.name, st.st_size, st.st_mtime_ns)


@dataclass
class ExistingRecordingsIndex:
    """Snapshot of folders, hours, and series indices already in ``recordings_dir``."""

    week_series: dict[int, list[str]] = field(default_factory=dict)
    used_hours_by_mmdd: dict[str, set[int]] = field(default_factory=dict)
    max_index_by_folder: dict[str, int] = field(default_factory=dict)
    max_index_by_series_key: dict[str, int] = field(default_factory=dict)
    known_series: list[str] = field(default_factory=list)


def scan_existing_recordings(recordings_dir: Path | None) -> ExistingRecordingsIndex:
    """Inspect existing folders/files in ``recordings_dir`` without modifying anything."""
    idx = ExistingRecordingsIndex()
    if recordings_dir is None or not recordings_dir.is_dir():
        return idx

    seen_series: set[str] = set()
    try:
        entries = sorted(recordings_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return idx

    for entry in entries:
        if not entry.is_dir():
            continue
        folder_name = entry.name
        series_for_folder: str | None = None

        week_match = _WEEK_FOLDER_RE.match(folder_name)
        if week_match:
            wk = int(week_match.group(1))
            series_name = week_match.group(2).strip()
            if series_name:
                idx.week_series.setdefault(wk, []).append(series_name)
                seen_series.add(series_name)
                series_for_folder = series_name
        else:
            cross_match = _CROSS_WEEK_FOLDER_RE.match(folder_name)
            if cross_match and folder_name != SUNDAY_SERVICE_SERIES:
                series_name = cross_match.group(1).strip()
                if series_name:
                    seen_series.add(series_name)
                    series_for_folder = series_name

        series_key = (
            format_series_names(series_for_folder)[1].lower()
            if series_for_folder
            else ""
        )

        try:
            files = sorted(entry.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue

        for f in files:
            if not f.is_file() or f.suffix.lower() != ".wav":
                continue
            hour_match = _EXISTING_HOUR_RE.match(f.name)
            if hour_match:
                mmdd_key = hour_match.group(1).lower()
                hour_val = int(hour_match.group(2))
                idx.used_hours_by_mmdd.setdefault(mmdd_key, set()).add(hour_val)

            num_match = _EXISTING_SERIES_NUM_RE.match(f.name)
            if num_match:
                num_val = int(num_match.group(1))
                cur_folder_max = idx.max_index_by_folder.get(folder_name, 0)
                if num_val > cur_folder_max:
                    idx.max_index_by_folder[folder_name] = num_val
                if series_key:
                    cur_series_max = idx.max_index_by_series_key.get(series_key, 0)
                    if num_val > cur_series_max:
                        idx.max_index_by_series_key[series_key] = num_val

    idx.known_series = sorted(seen_series, key=str.casefold)
    return idx


def classify_recording(
    parsed: ParsedFilename,
    duration_seconds: float | None,
    remembered_unused: bool,
    testimony_max_seconds: int,
) -> RecordingType:
    """Determine initial recording type ``L``, ``S``, ``T``, or ``D``."""
    if remembered_unused or not parsed.matched:
        return "D"
    if duration_seconds is not None and duration_seconds < testimony_max_seconds:
        return "T"
    if parsed.recorded_at.weekday() == 6:
        return "S"
    return "L"


def determine_series(
    recorded_at: datetime,
    existing_index: ExistingRecordingsIndex,
    series_table: dict[int, str],
) -> str:
    """Resolve lecture series from existing week folder, series table, or fallback."""
    wk = week_number(recorded_at)
    existing_for_week = existing_index.week_series.get(wk, [])
    if len(existing_for_week) == 1:
        return existing_for_week[0]
    if wk in series_table:
        return series_table[wk]
    return UNKNOWN_SERIES


def determine_hour(
    recorded_at: datetime,
    slots: tuple[HourSlot, ...],
    tolerance_min: int,
    used_hours: set[int],
) -> tuple[int, bool]:
    """Determine lecture hour for a recording, ensuring uniqueness and monotonic order.

    Returns ``(hour, hour_uncertain)``.
    """
    max_used = max(used_hours, default=0)

    def _next_free(start_after: int) -> int:
        candidate = start_after + 1
        while candidate in used_hours:
            candidate += 1
        return candidate

    if not slots:
        return _next_free(max_used), True

    file_minutes = recorded_at.hour * 60 + recorded_at.minute
    nearest_slot = min(slots, key=lambda s: abs(file_minutes - s.start_minutes))
    distance = abs(file_minutes - nearest_slot.start_minutes)

    if distance > tolerance_min:
        return _next_free(max_used), True

    primary = nearest_slot.hour
    if primary not in used_hours and primary > max_used:
        return primary, False

    alt = nearest_slot.alt_hour
    if alt is not None and alt not in used_hours and alt > max_used:
        return alt, False

    return _next_free(max_used), False


def determine_series_index(
    recorded_at: datetime,
    series: str,
    cross_week: bool,
    existing_index: ExistingRecordingsIndex,
    batch_series_counts: dict[str, int],
) -> tuple[int, str]:
    """Compute next ``NN`` for a lecture and return ``(next_index, series_counter_key)``."""
    folder_series, file_series = format_series_names(series)
    if cross_week:
        counter_key = f"cross:{file_series.lower()}"
        base = existing_index.max_index_by_series_key.get(file_series.lower(), 0)
    else:
        bare_folder = folder_series.lstrip("!").strip() or UNKNOWN_SERIES
        folder_name = f"w{week_number(recorded_at):02d} {bare_folder}"
        counter_key = f"folder:{folder_name.lower()}"
        base = existing_index.max_index_by_folder.get(folder_name, 0)

    already_in_batch = batch_series_counts.get(counter_key, 0)
    next_num = base + already_in_batch + 1
    batch_series_counts[counter_key] = already_in_batch + 1
    return next_num, counter_key


def _assign_testimony_collisions(rows: list[PlannedFile], sep: str = os.sep) -> None:
    """Ensure same-date and same-name testimony rows get ``_2``, ``_3`` suffixes."""
    counts: dict[tuple[date, str], int] = {}
    for row in rows:
        if row.rec_type != "T":
            continue
        key = (row.recorded_at.date(), row.testimony_name.strip().lower() or "unknown")
        num = counts.get(key, 0) + 1
        counts[key] = num
        generated = build_testimony_filename(
            row.recorded_at, row.testimony_name, collision_index=num
        )
        row.generated_rel_path = generated
        row.edited_rel_path = generated


def _build_rel_path_for_row(row: PlannedFile, sep: str = os.sep) -> str:
    if row.rec_type == "L":
        return build_lecture_rel_path(
            recorded_at=row.recorded_at,
            series=row.series,
            hour=row.hour,
            series_index=row.series_index,
            description=row.description,
            cross_week=row.cross_week,
            sep=sep,
        )
    if row.rec_type == "S":
        return build_sunday_rel_path(
            recorded_at=row.recorded_at,
            description=row.description,
            sep=sep,
        )
    if row.rec_type == "T":
        return build_testimony_filename(
            recorded_at=row.recorded_at,
            name=row.testimony_name,
        )
    return row.old_name


def plan_batch(
    config: NamerConfig,
    *,
    unused_keys: set[str] | None = None,
    duration_provider: Callable[[Path], float | None] | None = None,
    logger: logging.Logger | None = None,
    sep: str = os.sep,
    db: LectureIndexDB | None = None,
) -> tuple[list[PlannedFile], list[str], ExistingRecordingsIndex]:
    """Scan ``config.source_dir`` and produce an ordered list of ``PlannedFile`` rows."""
    active_unused = unused_keys or set()
    edit_map: dict[str, dict[str, str]] = {}
    if db is not None:
        try:
            edit_map = db.namer_edit_map()
        except Exception:
            if logger:
                logger.exception("Could not load the needs-editing queue from SQLite")
    existing_index = scan_existing_recordings(config.recordings_dir)
    series_table = load_series_table(config.series_table_path, logger=logger)
    if db is not None:
        try:
            series_table = {**series_table, **db.namer_series_week_map()}
        except Exception:
            if logger:
                logger.exception("Could not load series mapping from SQLite")
    testimony_entries = load_testimony_table(config.testimony_table_path, logger=logger)
    testimony_matcher = TestimonyMatcher(testimony_entries)

    all_series = set(existing_index.known_series) | set(series_table.values()) | {UNKNOWN_SERIES}
    available_series = sorted(all_series, key=str.casefold)

    if config.source_dir is None or not config.source_dir.is_dir():
        return [], available_series, existing_index

    scan_logger = logger or logging.getLogger("chapelsound.namer")
    wav_paths = find_wav_files(config.source_dir, scan_logger)

    probe = duration_provider or (lambda p: probe_audio_duration(p))

    parsed_items: list[tuple[Path, os.stat_result, ParsedFilename, float | None, bool]] = []
    for wav_path in wav_paths:
        try:
            st = wav_path.stat()
        except OSError as exc:
            if logger:
                logger.warning("Cannot stat %s: %s", wav_path, exc)
            continue
        parsed = parse_recording_filename(
            wav_path.name, config.filename_regex, st.st_mtime
        )
        src_key = make_source_key_from_stat(wav_path.name, st.st_size, st.st_mtime_ns)
        remembered = src_key in active_unused
        duration = probe(wav_path)
        parsed_items.append((wav_path, st, parsed, duration, remembered))

    # Process sorted by (recorded_at, old_name)
    parsed_items.sort(key=lambda item: (item[2].recorded_at, item[0].name.lower()))

    batch_hours_by_date: dict[date, set[int]] = {}
    batch_series_counts: dict[str, int] = {}
    testimony_name_counts: dict[tuple[date, str], int] = {}
    planned_rows: list[PlannedFile] = []

    for wav_path, st, parsed, duration, remembered in parsed_items:
        rec_type = classify_recording(
            parsed,
            duration,
            remembered_unused=remembered,
            testimony_max_seconds=config.testimony_max_seconds,
        )
        src_key = make_source_key_from_stat(wav_path.name, st.st_size, st.st_mtime_ns)
        mmdd_key = format_month_day(parsed.recorded_at).lower()
        day_date = parsed.recorded_at.date()

        used_hours = set(existing_index.used_hours_by_mmdd.get(mmdd_key, set()))
        used_hours.update(batch_hours_by_date.get(day_date, set()))

        series = determine_series(parsed.recorded_at, existing_index, series_table)
        hour = 1
        hour_uncertain = False
        series_index = 1
        testimony_name = "Unknown"
        status_notes: list[str] = []
        delete_unused = False
        edit_info = edit_map.get(src_key)
        if edit_info:
            status_notes.append("Marked for editing (skipped until cleared)")

        if (
            config.min_keep_seconds > 0
            and duration is not None
            and duration < config.min_keep_seconds
        ):
            rec_type = "D"
            delete_unused = True
            status_notes.append(
                "Auto-marked DELETE "
                f"(shorter than {config.min_keep_seconds} s)"
            )

        if parsed.date_from_mtime:
            status_notes.append("Date from mtime (name did not match)")
        if remembered:
            status_notes.append("Remembered as Unused")
        if rec_type == "L":
            week = week_number(parsed.recorded_at)
            week_series = existing_index.week_series.get(week, [])
            if len(week_series) > 1 and week not in series_table:
                status_notes.append(
                    "Multiple series this week — choose the series manually"
                )

        if rec_type == "T":
            testimony_name = testimony_matcher.claim_name(parsed.recorded_at)
            t_key = (day_date, testimony_name.strip().lower() or "unknown")
            t_count = testimony_name_counts.get(t_key, 0) + 1
            testimony_name_counts[t_key] = t_count
            gen_path = build_testimony_filename(
                parsed.recorded_at, testimony_name, collision_index=t_count
            )
        elif rec_type == "S":
            gen_path = build_sunday_rel_path(parsed.recorded_at, description="", sep=sep)
        elif rec_type == "L":
            hour, hour_uncertain = determine_hour(
                parsed.recorded_at,
                config.hour_slots,
                config.hour_tolerance_min,
                used_hours,
            )
            batch_hours_by_date.setdefault(day_date, set()).add(hour)
            series_index, _ = determine_series_index(
                parsed.recorded_at,
                series,
                cross_week=False,
                existing_index=existing_index,
                batch_series_counts=batch_series_counts,
            )
            if hour_uncertain:
                status_notes.append("Hour uncertain (outside slot tolerance)")
            gen_path = build_lecture_rel_path(
                recorded_at=parsed.recorded_at,
                series=series,
                hour=hour,
                series_index=series_index,
                description="",
                cross_week=False,
                sep=sep,
            )
        else:
            # Even for D rows, compute sensible fallback metadata if user switches to L/S/T
            hour, hour_uncertain = determine_hour(
                parsed.recorded_at,
                config.hour_slots,
                config.hour_tolerance_min,
                used_hours,
            )
            gen_path = wav_path.name

        planned_rows.append(
            PlannedFile(
                source_path=wav_path,
                old_name=wav_path.name,
                source_key=src_key,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                duration_seconds=duration,
                recorded_at=parsed.recorded_at,
                filename_matched=parsed.matched,
                date_from_mtime=parsed.date_from_mtime,
                rec_type=rec_type,
                series=series,
                cross_week=False,
                hour=hour,
                hour_uncertain=hour_uncertain,
                series_index=series_index,
                description="",
                testimony_name=testimony_name,
                archive_immediately=False,
                delete_unused=delete_unused,
                generated_rel_path=gen_path,
                edited_rel_path=gen_path,
                remembered_unused=remembered,
                status_note="; ".join(status_notes),
                needs_editing=bool(edit_info),
                edit_note=str((edit_info or {}).get("note", "")),
            )
        )

    return planned_rows, available_series, existing_index


def regenerate_batch_paths(
    rows: list[PlannedFile],
    target_row: PlannedFile,
    config: NamerConfig,
    existing_index: ExistingRecordingsIndex,
    *,
    recompute_indices_and_hours: bool = False,
    sep: str = os.sep,
) -> None:
    """Regenerate ``generated_rel_path`` / ``edited_rel_path`` after UI edits.

    When ``recompute_indices_and_hours`` is True (e.g., type or series or cross-week
    changed), lecture hours, series numbers, and testimony collision suffixes are
    re-evaluated cleanly in batch order for any non-manually-overridden aspects.
    """
    if recompute_indices_and_hours:
        batch_hours_by_date: dict[date, set[int]] = {}
        batch_series_counts: dict[str, int] = {}
        testimony_counts: dict[tuple[date, str], int] = {}

        for row in rows:
            day_date = row.recorded_at.date()
            mmdd_key = format_month_day(row.recorded_at).lower()
            if row.rec_type == "L":
                used = set(existing_index.used_hours_by_mmdd.get(mmdd_key, set()))
                used.update(batch_hours_by_date.get(day_date, set()))
                hour, uncertain = determine_hour(
                    row.recorded_at,
                    config.hour_slots,
                    config.hour_tolerance_min,
                    used,
                )
                row.hour = hour
                row.hour_uncertain = uncertain
                batch_hours_by_date.setdefault(day_date, set()).add(hour)
                row.series_index, _ = determine_series_index(
                    row.recorded_at,
                    row.series,
                    cross_week=row.cross_week,
                    existing_index=existing_index,
                    batch_series_counts=batch_series_counts,
                )
                new_path = _build_rel_path_for_row(row, sep=sep)
                if row is target_row or row.edited_rel_path == row.generated_rel_path:
                    row.edited_rel_path = new_path
                row.generated_rel_path = new_path
            elif row.rec_type == "T":
                t_key = (
                    day_date,
                    row.testimony_name.strip().lower() or "unknown",
                )
                cnt = testimony_counts.get(t_key, 0) + 1
                testimony_counts[t_key] = cnt
                new_path = build_testimony_filename(
                    row.recorded_at, row.testimony_name, collision_index=cnt
                )
                if row is target_row or row.edited_rel_path == row.generated_rel_path:
                    row.edited_rel_path = new_path
                row.generated_rel_path = new_path
            else:
                new_path = _build_rel_path_for_row(row, sep=sep)
                if row is target_row:
                    row.edited_rel_path = new_path
                row.generated_rel_path = new_path
        return

    # Simple property edit (description / testimony name) on target_row
    if target_row.rec_type == "T":
        counts: dict[tuple[date, str], int] = {}
        for row in rows:
            if row.rec_type != "T":
                continue
            t_key = (
                row.recorded_at.date(),
                row.testimony_name.strip().lower() or "unknown",
            )
            cnt = counts.get(t_key, 0) + 1
            counts[t_key] = cnt
            if row is target_row:
                new_path = build_testimony_filename(
                    row.recorded_at, row.testimony_name, collision_index=cnt
                )
                row.generated_rel_path = new_path
                row.edited_rel_path = new_path
        return

    new_path = _build_rel_path_for_row(target_row, sep=sep)
    target_row.generated_rel_path = new_path
    target_row.edited_rel_path = new_path


def apply_edited_lecture_name(
    rows: list[PlannedFile],
    target_row: PlannedFile,
    edited_rel_path: str,
    sep: str = os.sep,
) -> bool:
    """Propagate a manually edited lecture number/description into the model.

    The filename is the user-facing source of truth: parsing it here keeps the
    embedded tags (track number/description) in sync and renumbers the later
    lectures in the same folder.  Returns ``True`` when something changed.
    """
    if target_row.rec_type != "L":
        return False
    normalized = edited_rel_path.replace("\\", sep).replace("/", sep)
    file_part = normalized.split(sep)[-1]
    match = _EDITED_LECTURE_NAME_RE.match(file_part)
    if not match:
        return False
    try:
        new_index = int(match.group("index"))
    except (TypeError, ValueError):
        return False
    if new_index < 1:
        return False

    changed = False
    if target_row.series_index != new_index:
        target_row.series_index = new_index
        changed = True
    new_desc = (match.group("desc") or "").strip()
    if target_row.description != new_desc:
        target_row.description = new_desc
        changed = True

    def _folder(text: str) -> str:
        return text.replace("/", sep).replace("\\", sep).rpartition(sep)[0]

    target_folder = _folder(target_row.generated_rel_path)
    following = [
        row
        for row in rows
        if row is not target_row
        and row.rec_type == "L"
        and _folder(row.generated_rel_path) == target_folder
        and (row.recorded_at, row.old_name.lower())
        > (target_row.recorded_at, target_row.old_name.lower())
    ]
    following.sort(key=lambda row: (row.recorded_at, row.old_name.lower()))
    next_index = new_index
    for row in following:
        next_index += 1
        if row.series_index != next_index:
            row.series_index = next_index
            changed = True
        if row.edited_rel_path == row.generated_rel_path:
            row.generated_rel_path = _build_rel_path_for_row(row, sep=sep)
            row.edited_rel_path = row.generated_rel_path
    return changed


def find_duplicate_targets(
    rows: list[PlannedFile],
    config: NamerConfig,
) -> set[int]:
    """Return row indices whose effective destination paths collide within the batch."""
    seen_targets: dict[str, list[int]] = {}
    for idx, row in enumerate(rows):
        if row.rec_type == "D" or row.needs_editing:
            continue
        rel = Path(row.edited_rel_path.replace("\\", "/"))
        if row.rec_type in ("L", "S"):
            base = config.recordings_dir or Path("__recordings__")
            key = f"rec:{(base / rel).as_posix().lower()}"
            seen_targets.setdefault(key, []).append(idx)
        elif row.rec_type == "T":
            filename = rel.name
            if not row.archive_immediately:
                pub_base = config.testimony_dir or Path("__testimony__")
                pub_key = f"pub:{(pub_base / filename).as_posix().lower()}"
                seen_targets.setdefault(pub_key, []).append(idx)
            arch_base = config.testimony_archive_dir or Path("__archive__")
            arch_key = f"arch:{(arch_base / filename).as_posix().lower()}"
            seen_targets.setdefault(arch_key, []).append(idx)

    duplicates: set[int] = set()
    for indices in seen_targets.values():
        if len(indices) > 1:
            duplicates.update(indices)
    return duplicates
