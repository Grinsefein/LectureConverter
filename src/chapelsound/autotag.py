"""Automatic tag derivation from source filenames and Auto Namer plans.

Explicit template/manual values always win.  Automatic values only fill empty
fields, apart from the track number, which follows the plan when auto-track is
enabled.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from chapelsound.filename_regex import DEFAULT_SOURCE_FILENAME_REGEX, parse_source_filename
from chapelsound.models import AudioMetadata, ConversionOptions

if TYPE_CHECKING:
    from chapelsound.namer.models import PlannedFile


def _format_datetime(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def metadata_from_source_path(
    path: Path,
    pattern: str = DEFAULT_SOURCE_FILENAME_REGEX,
    fallback_mtime: float | None = None,
) -> AudioMetadata:
    """Build a minimal metadata set from a recording filename."""
    try:
        st = path.stat()
        mtime = st.st_mtime if fallback_mtime is None else fallback_mtime
        size = st.st_size
    except OSError:
        mtime = 0.0
        size = 0
    parsed = parse_source_filename(path.name, pattern, mtime)
    meta = AudioMetadata()
    meta.title = path.stem
    meta.source_format = path.suffix.lstrip(".").upper()
    if size:
        meta.source_filesize = str(size)
    if parsed.matched:
        meta.datetime_str = _format_datetime(parsed.recorded_at)
        meta.recording_year = parsed.recorded_at.strftime("%Y")
    elif mtime:
        meta.recording_year = datetime.fromtimestamp(mtime).strftime("%Y")
    return meta


def metadata_from_planned_file(
    row: "PlannedFile",
    base: AudioMetadata | None = None,
) -> AudioMetadata:
    """Build tags for a planned Auto Namer row."""
    meta = replace(
        base or AudioMetadata(),
        chapters=list((base or AudioMetadata()).chapters),
        synced_lyrics=list((base or AudioMetadata()).synced_lyrics),
        custom_tags=dict((base or AudioMetadata()).custom_tags),
    )
    auto = AudioMetadata()
    auto.datetime_str = _format_datetime(row.recorded_at)
    auto.recording_year = row.recorded_at.strftime("%Y")
    auto.source_format = row.source_path.suffix.lstrip(".").upper()
    if row.size:
        auto.source_filesize = str(row.size)
    if row.duration_seconds:
        auto.duration = str(int(round(row.duration_seconds)))

    if row.rec_type == "T":
        name = row.testimony_name.strip() or row.description.strip()
        auto.title = name or row.old_name.rsplit(".", 1)[0]
        auto.album = "Testimonies"
        auto.series = "Testimonies"
        auto.speaker = name
        auto.genre = "Testimony"
        auto.comment = "Testimony"
    elif row.rec_type == "S":
        auto.title = row.description.strip() or "Sunday Service"
        auto.album = "Sunday Services"
        auto.series = "Sunday Services"
        auto.genre = "Sermon"
    else:
        auto.title = row.description.strip() or row.series.strip() or row.old_name.rsplit(".", 1)[0]
        auto.album = row.series.strip()
        auto.series = row.series.strip()
        auto.lecture_hour = f"Hour {row.hour}" if row.hour else ""
        auto.track_number = f"{row.series_index:02d}" if row.series_index else ""
        auto.genre = "Lecture"

    return merge_metadata(meta, auto)


def merge_metadata(base: AudioMetadata, auto: AudioMetadata) -> AudioMetadata:
    """Fill empty fields in ``base`` from ``auto`` (base wins where set)."""
    merged = replace(
        base,
        chapters=list(base.chapters),
        synced_lyrics=list(base.synced_lyrics),
        custom_tags=dict(base.custom_tags),
    )
    for field_name in (
        "title",
        "speaker",
        "co_speaker",
        "album",
        "series",
        "album_artist",
        "datetime_str",
        "term",
        "lecture_hour",
        "track_number",
        "disc_number",
        "genre",
        "publisher",
        "copyright_text",
        "language",
        "comment",
        "recording_year",
        "source_format",
        "source_filesize",
        "duration",
    ):
        if not str(getattr(merged, field_name)).strip():
            value = str(getattr(auto, field_name)).strip()
            if value:
                setattr(merged, field_name, value)
    for key, value in auto.custom_tags.items():
        merged.custom_tags.setdefault(key, value)
    return merged


def apply_metadata_autofill(
    meta: AudioMetadata,
    source_path: Path,
    options: ConversionOptions,
) -> AudioMetadata:
    """Apply filename-derived autofill when enabled."""
    if not options.metadata_autofill:
        return meta
    auto = metadata_from_source_path(source_path)
    merged = merge_metadata(meta, auto)
    if options.metadata_auto_track and not merged.track_number.strip():
        merged.track_number = str(options.metadata_track_start)
    return merged
