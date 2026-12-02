"""Dataclasses and typed configuration models for the Auto Namer feature."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from chapelsound.config import (
    DEFAULT_NAMER_FILENAME_REGEX,
    DEFAULT_NAMER_HOUR_SLOTS,
    DEFAULT_NAMER_HOUR_TOLERANCE_MIN,
    DEFAULT_NAMER_MIN_KEEP_SECONDS,
    DEFAULT_NAMER_TESTIMONY_MAX_SECONDS,
    DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS,
)
from chapelsound.fs_utils import normalize_path

RecordingType = Literal["L", "S", "T", "D"]


def parse_hhmm_to_minutes(hhmm: str) -> int:
    """Parse ``HH:MM`` into minutes since midnight."""
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time: {hhmm!r}")
    hours = int(parts[0])
    minutes = int(parts[1])
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"Time out of range: {hhmm!r}")
    return hours * 60 + minutes


def format_minutes_hhmm(total_minutes: int) -> str:
    """Format minutes since midnight as ``HH:MM``."""
    clamped = max(0, min(23 * 60 + 59, int(total_minutes)))
    return f"{clamped // 60:02d}:{clamped % 60:02d}"


@dataclass(frozen=True)
class HourSlot:
    """Scheduled lecture hour window with optional evening fallback hour."""

    hour: int
    alt_hour: int | None
    start_minutes: int
    end_minutes: int

    @property
    def start_str(self) -> str:
        return format_minutes_hhmm(self.start_minutes)

    @property
    def end_str(self) -> str:
        return format_minutes_hhmm(self.end_minutes)

    def to_dict(self) -> dict[str, object]:
        return {
            "hour": self.hour,
            "alt_hour": self.alt_hour,
            "start": self.start_str,
            "end": self.end_str,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> HourSlot:
        hour = int(raw["hour"])  # type: ignore[arg-type]
        if hour < 1:
            raise ValueError("hour must be >= 1")
        alt_raw = raw.get("alt_hour")
        alt_hour = int(alt_raw) if alt_raw not in (None, "", "-") else None  # type: ignore[arg-type]
        if alt_hour is not None and alt_hour < 1:
            raise ValueError("alt_hour must be >= 1")
        start_minutes = parse_hhmm_to_minutes(str(raw["start"]))
        end_minutes = parse_hhmm_to_minutes(str(raw["end"]))
        return cls(
            hour=hour,
            alt_hour=alt_hour,
            start_minutes=start_minutes,
            end_minutes=end_minutes,
        )


def default_hour_slots() -> tuple[HourSlot, ...]:
    return tuple(HourSlot.from_dict(item) for item in DEFAULT_NAMER_HOUR_SLOTS)


@dataclass(frozen=True)
class TestimonyEntry:
    """One row from the testimony CSV table."""

    entry_date: date
    period: str  # "Morning", "Afternoon", "Evening"
    name: str


@dataclass(frozen=True)
class ParsedFilename:
    """Result of parsing a recording timestamp from a source WAV filename."""

    matched: bool
    recorded_at: datetime
    date_from_mtime: bool


@dataclass(frozen=True)
class NamerConfig:
    """Typed Auto Namer configuration derived from settings.json."""

    source_dir: Path | None = None
    recordings_dir: Path | None = None
    testimony_dir: Path | None = None
    testimony_archive_dir: Path | None = None
    testimony_table_path: Path | None = None
    series_table_path: Path | None = None
    filename_regex: str = DEFAULT_NAMER_FILENAME_REGEX
    testimony_max_seconds: int = DEFAULT_NAMER_TESTIMONY_MAX_SECONDS
    testimony_public_days: int = DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS
    min_keep_seconds: int = DEFAULT_NAMER_MIN_KEEP_SECONDS
    close_on_source_disconnect: bool = True
    hour_slots: tuple[HourSlot, ...] = field(default_factory=default_hour_slots)
    hour_tolerance_min: int = DEFAULT_NAMER_HOUR_TOLERANCE_MIN
    autoopen_on_drive_insert: bool = False
    archive_after_copy: bool = True

    @classmethod
    def from_settings(cls, settings: dict[str, object]) -> NamerConfig:
        raw_slots = settings.get("namer_hour_slots")
        slots: list[HourSlot] = []
        if isinstance(raw_slots, list):
            for item in raw_slots:
                if isinstance(item, dict):
                    try:
                        slots.append(HourSlot.from_dict(item))
                    except (KeyError, TypeError, ValueError):
                        continue
        if not slots:
            slots = list(default_hour_slots())

        return cls(
            source_dir=normalize_path(str(settings.get("namer_source_dir", ""))),
            recordings_dir=normalize_path(str(settings.get("namer_recordings_dir", ""))),
            testimony_dir=normalize_path(str(settings.get("namer_testimony_dir", ""))),
            testimony_archive_dir=normalize_path(
                str(settings.get("namer_testimony_archive_dir", ""))
            ),
            testimony_table_path=normalize_path(
                str(settings.get("namer_testimony_table", ""))
            ),
            series_table_path=normalize_path(str(settings.get("namer_series_table", ""))),
            filename_regex=str(
                settings.get("namer_filename_regex") or DEFAULT_NAMER_FILENAME_REGEX
            ),
            testimony_max_seconds=int(
                settings.get(
                    "namer_testimony_max_seconds", DEFAULT_NAMER_TESTIMONY_MAX_SECONDS
                )  # type: ignore[arg-type]
            ),
            testimony_public_days=int(
                settings.get(
                    "namer_testimony_public_days", DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS
                )  # type: ignore[arg-type]
            ),
            min_keep_seconds=int(
                settings.get(
                    "namer_min_keep_seconds", DEFAULT_NAMER_MIN_KEEP_SECONDS
                )  # type: ignore[arg-type]
            ),
            close_on_source_disconnect=bool(
                settings.get("namer_close_on_source_disconnect", True)
            ),
            hour_slots=tuple(slots),
            hour_tolerance_min=int(
                settings.get(
                    "namer_hour_tolerance_min", DEFAULT_NAMER_HOUR_TOLERANCE_MIN
                )  # type: ignore[arg-type]
            ),
            autoopen_on_drive_insert=bool(
                settings.get("namer_autoopen_on_drive_insert", False)
            ),
            archive_after_copy=bool(settings.get("namer_archive_after_copy", True)),
        )


@dataclass
class PlannedFile:
    """Mutable inspection row representing one WAV file in an Auto Namer batch."""

    source_path: Path
    old_name: str
    source_key: str
    size: int
    mtime_ns: int
    duration_seconds: float | None
    recorded_at: datetime
    filename_matched: bool
    date_from_mtime: bool
    rec_type: RecordingType
    series: str
    cross_week: bool
    hour: int
    hour_uncertain: bool
    series_index: int
    description: str
    testimony_name: str
    archive_immediately: bool
    delete_unused: bool
    generated_rel_path: str
    edited_rel_path: str
    remembered_unused: bool = False
    status_note: str = ""
    needs_editing: bool = False
    edit_note: str = ""


@dataclass(frozen=True)
class FileActionOutcome:
    """Execution outcome for one row in the Auto Namer batch."""

    source_path: Path
    rec_type: RecordingType
    # "copied", "unused", "deleted_unused", "needs_editing", "failed", "cancelled"
    action: str
    destinations: tuple[Path, ...] = ()
    source_deleted: bool = False
    error: str = ""


@dataclass(frozen=True)
class ExecutionResult:
    """Summary of running execute_plan across all rows."""

    outcomes: tuple[FileActionOutcome, ...]
    copied_count: int
    deleted_count: int
    unused_count: int
    error_count: int
    cancelled: bool = False


@dataclass(frozen=True)
class ExpiryResult:
    """Summary of public testimony expiration."""

    deleted_files: tuple[Path, ...]
    skipped_no_archive: tuple[Path, ...]
    errors: tuple[tuple[Path, str], ...]
    preview_files: tuple[Path, ...] = ()
