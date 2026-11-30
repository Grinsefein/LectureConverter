"""Central parsing and validation for source recording filenames.

The Auto Namer and the automatic tagging code both need to pull a recording
date/time out of a filename.  Keeping the regular-expression rules in one
place avoids the previous situation where the settings dialog, the config
validator, and the planner each implemented slightly different checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

DEFAULT_SOURCE_FILENAME_REGEX = r"^REC(?P<date>\d{8})[_-]?(?P<time>\d{6})\.\w+$"

_DATE_FORMATS: tuple[str, ...] = (
    "%Y%m%d",
    "%Y-%m-%d",
    "%Y_%m_%d",
    "%y%m%d",
    "%y-%m-%d",
)
_TIME_FORMATS: tuple[str, ...] = ("%H%M%S", "%H-%M-%S", "%H_%M_%S", "%H%M", "%H")


@dataclass(frozen=True)
class ParsedSourceName:
    """Result of matching a source filename against the configured regex."""

    matched: bool
    recorded_at: datetime
    date_from_mtime: bool
    groups: dict[str, str]
    pattern: str


def compile_source_regex(pattern: str) -> re.Pattern[str]:
    """Compile a source-filename pattern case-insensitively."""
    return re.compile(pattern or DEFAULT_SOURCE_FILENAME_REGEX, re.IGNORECASE)


def validate_source_regex(pattern: str) -> str | None:
    """Return a human-readable error, or ``None`` when the pattern is usable."""
    text = (pattern or "").strip()
    if not text:
        return "Filename regex must not be empty."
    try:
        compiled = compile_source_regex(text)
    except re.error as exc:
        return f"Filename regex is invalid: {exc}"

    groups = set(compiled.groupindex)
    has_date_time = "date" in groups and "time" in groups
    has_parts = {"year", "month", "day"}.issubset(groups)
    if not has_date_time and not has_parts:
        return (
            "Filename regex must define named groups (?P<date>...) and (?P<time>...), "
            "or (?P<year>...), (?P<month>...), and (?P<day>...)."
        )
    return None


def _parse_date_time(groups: dict[str, str]) -> datetime | None:
    date_text = (groups.get("date") or "").strip()
    time_text = (groups.get("time") or "").strip()
    if date_text and time_text:
        for date_fmt in _DATE_FORMATS:
            for time_fmt in _TIME_FORMATS:
                try:
                    return datetime.strptime(
                        f"{date_text}{time_text}", f"{date_fmt}{time_fmt}"
                    )
                except ValueError:
                    continue
        return None

    try:
        year = int(groups.get("year", ""))
        month = int(groups.get("month", ""))
        day = int(groups.get("day", ""))
        hour = int(groups.get("hour", 0) or 0)
        minute = int(groups.get("minute", 0) or 0)
        second = int(groups.get("second", 0) or 0)
    except (TypeError, ValueError):
        return None
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def parse_source_filename(
    filename: str,
    pattern: str = DEFAULT_SOURCE_FILENAME_REGEX,
    fallback_mtime: float = 0.0,
) -> ParsedSourceName:
    """Parse a recording date/time from ``filename``.

    When the name does not match, or the captured date is invalid, the file
    modification time is used and ``date_from_mtime`` is set.
    """
    try:
        match = compile_source_regex(pattern).match(filename)
    except re.error:
        match = None

    if match is not None:
        groups = {
            key: value
            for key, value in match.groupdict().items()
            if value is not None
        }
        recorded_at = _parse_date_time(groups)
        if recorded_at is not None:
            return ParsedSourceName(
                matched=True,
                recorded_at=recorded_at,
                date_from_mtime=False,
                groups=groups,
                pattern=pattern,
            )

    return ParsedSourceName(
        matched=False,
        recorded_at=datetime.fromtimestamp(fallback_mtime),
        date_from_mtime=True,
        groups={},
        pattern=pattern,
    )


def describe_source_regex(pattern: str) -> str:
    """Return a short display string for a pattern (used in error messages)."""
    return (pattern or DEFAULT_SOURCE_FILENAME_REGEX).strip()
