"""Pure naming, date parsing, sanitization, and protected-part validation helpers."""

from __future__ import annotations

from datetime import date, datetime
import os
import re

from chapelsound.fs_utils import INVALID_FILENAME_CHARS, sanitize_filename
from chapelsound.namer.models import ParsedFilename, PlannedFile

MONTH_ABBR: tuple[str, ...] = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

MONTH_NAME_TO_NUM: dict[str, int] = {
    abbr.lower(): idx for idx, abbr in enumerate(MONTH_ABBR) if abbr
}

SUNDAY_SERVICE_SERIES = "!SundayServices"
UNKNOWN_SERIES = "UnknownSeries"

_WORD_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_DATE_PREFIX_RE = re.compile(r"^[A-Za-z]{3}\d{2}(?=_|\.|$)")
_HOUR_TOKEN_RE = re.compile(r"(?<=_)hour\d+(?=_|\.|$)")
_WEEK_PREFIX_RE = re.compile(r"^w\d{2}(?=\s|$)")


def week_number(dt: date | datetime) -> int:
    """Return the Monday-start ISO week number (1..53)."""
    return dt.isocalendar().week


def format_month_day(dt: date | datetime) -> str:
    """Return fixed English ``{Mmm}{DD}`` prefix independent of OS locale."""
    return f"{MONTH_ABBR[dt.month]}{dt.day:02d}"


def sanitize_optional_segment(text: str) -> str:
    """Sanitize an optional description or name segment without a default placeholder."""
    raw = text.strip().strip(".")
    if not raw:
        return ""
    cleaned = "".join(
        "_" if ch in INVALID_FILENAME_CHARS or ord(ch) < 32 else ch for ch in raw
    )
    return cleaned.strip().strip(".")


def to_camel_case(text: str) -> str:
    """Convert text to CamelCase, dropping ``!`` and preserving internal uppercase."""
    stripped = text.replace("!", "")
    tokens = _WORD_TOKEN_RE.findall(stripped)
    return "".join(token[0].upper() + token[1:] for token in tokens if token)


def format_series_names(raw_series: str) -> tuple[str, str]:
    """Return ``(folder_series, file_series)`` following section 4.4 rules."""
    trimmed = raw_series.strip()
    if not trimmed:
        return UNKNOWN_SERIES, UNKNOWN_SERIES

    has_spaces = any(ch.isspace() for ch in trimmed)
    sanitized = sanitize_filename(trimmed)
    if has_spaces:
        file_series = to_camel_case(sanitized) or UNKNOWN_SERIES
        return sanitized, file_series

    file_series = sanitized.replace("!", "") or UNKNOWN_SERIES
    return sanitized, file_series


def parse_recording_filename(
    filename: str,
    regex_pattern: str,
    fallback_mtime: float,
) -> ParsedFilename:
    """Parse recording date/time from filename; fall back to file mtime on mismatch."""
    try:
        pattern = re.compile(regex_pattern, re.IGNORECASE)
        match = pattern.match(filename)
    except re.error:
        match = None

    if match is not None:
        groups = match.groupdict()
        date_str = groups.get("date")
        time_str = groups.get("time")
        if date_str and time_str:
            try:
                recorded_at = datetime.strptime(f"{date_str}{time_str}", "%Y%m%d%H%M%S")
                return ParsedFilename(
                    matched=True,
                    recorded_at=recorded_at,
                    date_from_mtime=False,
                )
            except ValueError:
                pass

    return ParsedFilename(
        matched=False,
        recorded_at=datetime.fromtimestamp(fallback_mtime),
        date_from_mtime=True,
    )


def build_lecture_rel_path(
    recorded_at: datetime,
    series: str,
    hour: int,
    series_index: int,
    description: str = "",
    cross_week: bool = False,
    sep: str = os.sep,
) -> str:
    """Build relative destination path for a regular Lecture (``L``)."""
    folder_series, file_series = format_series_names(series)
    if cross_week:
        folder = (
            folder_series
            if folder_series.startswith("!")
            else f"!{folder_series}"
        )
    else:
        bare_folder = folder_series.lstrip("!").strip() or UNKNOWN_SERIES
        folder = f"w{week_number(recorded_at):02d} {bare_folder}"

    mmdd = format_month_day(recorded_at)
    desc = sanitize_optional_segment(description)
    desc_suffix = f"_{desc}" if desc else ""
    filename = f"{mmdd}_hour{hour}_{file_series}_{series_index:02d}{desc_suffix}.wav"
    return f"{folder}{sep}{filename}"


def build_sunday_rel_path(
    recorded_at: datetime,
    description: str = "",
    sep: str = os.sep,
) -> str:
    """Build relative destination path for a Sunday Service Lecture (``S``)."""
    mmdd = format_month_day(recorded_at)
    desc = sanitize_optional_segment(description)
    desc_suffix = f"_{desc}" if desc else ""
    return f"{SUNDAY_SERVICE_SERIES}{sep}{mmdd}_SundayServices{desc_suffix}.wav"


def build_testimony_filename(
    recorded_at: datetime,
    name: str,
    collision_index: int = 1,
) -> str:
    """Build filename for a Testimony (``T``)."""
    mmdd = format_month_day(recorded_at)
    clean_name = sanitize_optional_segment(name) or "Unknown"
    suffix = f"_{collision_index}" if collision_index > 1 else ""
    return f"{mmdd}_Testimony_{clean_name}{suffix}.wav"


def _normalize_sep(path_text: str, sep: str) -> str:
    return path_text.replace("\\", sep).replace("/", sep)


def _ensure_wav_suffix(filename: str) -> str:
    if filename.lower().endswith(".wav"):
        return filename[:-4] + ".wav"
    return filename + ".wav"


def _protect_mmdd_prefix(filename: str, expected_mmdd: str) -> tuple[str, bool]:
    match = _DATE_PREFIX_RE.match(filename)
    if match:
        if match.group(0) == expected_mmdd:
            return filename, False
        return expected_mmdd + filename[match.end() :], True
    stripped = filename.lstrip("_")
    return f"{expected_mmdd}_{stripped}" if stripped else f"{expected_mmdd}.wav", True


def _protect_hour_token(
    filename: str, expected_mmdd: str, expected_hour: str
) -> tuple[str, bool]:
    match = _HOUR_TOKEN_RE.search(filename)
    if match:
        if match.group(0) == expected_hour:
            return filename, False
        return filename[: match.start()] + expected_hour + filename[match.end() :], True

    prefix = f"{expected_mmdd}_"
    if filename.startswith(prefix):
        rest = filename[len(prefix) :].lstrip("_")
        return f"{prefix}{expected_hour}_{rest}", True
    return f"{prefix}{expected_hour}_{filename}", True


def enforce_protected_name_parts(
    edited_path: str,
    row: PlannedFile,
    sep: str = os.sep,
) -> tuple[str, bool, str]:
    """Revert edits to protected ``MmmDD``, ``wXX``, and ``hourN`` segments.

    ``!`` in cross-week folder names may be removed freely.
    """
    if row.rec_type == "D":
        if edited_path.strip() != row.old_name:
            return row.old_name, True, "Reverted Do Not Use row to original filename."
        return row.old_name, False, ""

    cleaned = _normalize_sep(edited_path.strip(), sep).strip(sep)
    if not cleaned:
        return row.generated_rel_path, True, "Empty name reverted to generated path."

    expected_mmdd = format_month_day(row.recorded_at)
    reverted_parts: list[str] = []

    if row.rec_type == "T":
        file_part = cleaned.split(sep)[-1]
        if sep in cleaned:
            reverted_parts.append("folder")
        file_part = _ensure_wav_suffix(file_part)
        file_part, date_rev = _protect_mmdd_prefix(file_part, expected_mmdd)
        if date_rev:
            reverted_parts.append("date")
        was_reverted = bool(reverted_parts)
        msg = (
            f"Reverted protected {', '.join(reverted_parts)} part."
            if was_reverted
            else ""
        )
        return file_part, was_reverted, msg

    # Lecture ("L") or Sunday Service ("S")
    gen_norm = _normalize_sep(row.generated_rel_path, sep)
    gen_folder, _, gen_file = gen_norm.rpartition(sep)

    if sep in cleaned:
        folder_part, _, file_part = cleaned.rpartition(sep)
    else:
        folder_part = gen_folder
        file_part = cleaned
        reverted_parts.append("folder")

    if not folder_part.strip():
        folder_part = gen_folder
        reverted_parts.append("folder")

    if row.rec_type == "L":
        if not row.cross_week:
            expected_week = f"w{week_number(row.recorded_at):02d}"
            week_match = _WEEK_PREFIX_RE.match(folder_part.strip())
            if week_match:
                if week_match.group(0) != expected_week:
                    remainder = folder_part.strip()[week_match.end() :].lstrip()
                    folder_part = (
                        f"{expected_week} {remainder}" if remainder else expected_week
                    )
                    reverted_parts.append("week")
            else:
                folder_part = f"{expected_week} {folder_part.strip()}"
                reverted_parts.append("week")

        file_part = _ensure_wav_suffix(file_part)
        file_part, date_rev = _protect_mmdd_prefix(file_part, expected_mmdd)
        if date_rev:
            reverted_parts.append("date")
        expected_hour = f"hour{row.hour}"
        file_part, hour_rev = _protect_hour_token(
            file_part, expected_mmdd, expected_hour
        )
        if hour_rev:
            reverted_parts.append("hour")
    else:
        # Sunday Service ("S")
        file_part = _ensure_wav_suffix(file_part)
        file_part, date_rev = _protect_mmdd_prefix(file_part, expected_mmdd)
        if date_rev:
            reverted_parts.append("date")

    final_path = f"{folder_part.strip()}{sep}{file_part.strip()}"
    was_reverted = bool(reverted_parts)
    msg = (
        f"Reverted protected {', '.join(dict.fromkeys(reverted_parts))} part."
        if was_reverted
        else ""
    )
    return final_path, was_reverted, msg
