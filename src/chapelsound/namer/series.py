"""Cascading lecture-series rename across folders, filenames, tags, and SQLite."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re

from chapelsound.db import LectureIndexDB
from chapelsound.metadata import (
    apply_metadata_to_file_and_sync_db,
    read_audio_metadata,
    write_audio_metadata,
)
from chapelsound.namer.executor import resolve_unique_destination
from chapelsound.namer.naming import (
    SUNDAY_SERVICE_SERIES,
    format_series_names,
)

_AUDIO_SUFFIXES = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus"}
_TAGGABLE_SUFFIXES = {".mp3", ".flac", ".m4a", ".ogg", ".opus"}
_WEEK_DIR_RE = re.compile(r"^(w\d{2}\s+)(.+)$")
_CROSS_DIR_RE = re.compile(r"^(!)(.+)$")


@dataclass
class SeriesRenameResult:
    renamed_folders: list[tuple[str, str]] = field(default_factory=list)
    renamed_files: list[tuple[str, str]] = field(default_factory=list)
    retagged_files: list[str] = field(default_factory=list)
    db_records_updated: int = 0
    series_rows_updated: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _replace_file_series(filename: str, old_file: str, new_file: str) -> str:
    marker = f"_{old_file}_"
    if marker in filename:
        return filename.replace(marker, f"_{new_file}_", 1)
    return filename


def _series_directories(
    recordings_dir: Path, old_folder: str
) -> list[tuple[Path, str]]:
    matches: list[tuple[Path, str]] = []
    try:
        entries = sorted(recordings_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return matches
    for entry in entries:
        if not entry.is_dir():
            continue
        if entry.name == SUNDAY_SERVICE_SERIES:
            continue
        week_match = _WEEK_DIR_RE.match(entry.name)
        if week_match and week_match.group(2).casefold() == old_folder.casefold():
            matches.append((entry, week_match.group(1)))
            continue
        cross_match = _CROSS_DIR_RE.match(entry.name)
        if cross_match and cross_match.group(2).casefold() == old_folder.casefold():
            matches.append((entry, cross_match.group(1)))
    return matches


def rename_series(
    recordings_dir: Path | None,
    old_name: str,
    new_name: str,
    *,
    rename_folders: bool = True,
    rename_files: bool = True,
    retag_audio: bool = True,
    db: LectureIndexDB | None = None,
    logger: logging.Logger | None = None,
    dry_run: bool = False,
) -> SeriesRenameResult:
    """Rename a lecture series everywhere it appears under ``recordings_dir``."""
    result = SeriesRenameResult()
    if recordings_dir is None or not recordings_dir.is_dir():
        result.errors.append("Recordings folder is not configured or unavailable.")
        return result

    old_folder, old_file = format_series_names(old_name)
    new_folder, new_file = format_series_names(new_name)
    if not new_name.strip() or new_folder == old_folder:
        result.errors.append("Enter a different, non-empty series name.")
        return result

    directories = _series_directories(recordings_dir, old_folder)
    if not directories:
        result.errors.append(f"No folders found for series '{old_folder}'.")
        return result

    path_mapping: dict[str, str] = {}
    retag_targets: list[Path] = []

    for src_dir, prefix in directories:
        dest_dir = src_dir.with_name(f"{prefix}{new_folder}") if rename_folders else src_dir
        if rename_folders and dest_dir != src_dir and dest_dir.exists():
            result.errors.append(f"Target folder already exists: {dest_dir}")
            continue

        try:
            files = [p for p in src_dir.rglob("*") if p.is_file()]
        except OSError as exc:
            result.errors.append(f"Could not list {src_dir}: {exc}")
            continue

        if rename_folders and not dry_run:
            try:
                src_dir.rename(dest_dir)
            except OSError as exc:
                result.errors.append(f"Could not rename folder {src_dir}: {exc}")
                continue
        if src_dir != dest_dir:
            result.renamed_folders.append((str(src_dir), str(dest_dir)))

        for old_path in files:
            try:
                relative = old_path.relative_to(src_dir)
            except ValueError:
                continue
            current = dest_dir / relative
            if rename_files and old_path.suffix.lower() in _AUDIO_SUFFIXES:
                new_filename = _replace_file_series(
                    old_path.name, old_file, new_file
                )
            else:
                new_filename = old_path.name
            target = current.with_name(new_filename)
            if target != current and target.exists():
                target = resolve_unique_destination(target)

            old_abs = str(old_path.resolve())
            target_abs = str(target.resolve())
            if old_abs != target_abs:
                path_mapping[old_abs] = target_abs

            if target != current and not dry_run:
                try:
                    current.rename(target)
                except OSError as exc:
                    result.errors.append(f"Could not rename {current}: {exc}")
                    continue
                result.renamed_files.append((str(current), str(target)))

            if (
                retag_audio
                and target.suffix.lower() in _TAGGABLE_SUFFIXES
                and target.exists()
            ):
                retag_targets.append(target)

    if db is not None and path_mapping and not dry_run:
        try:
            result.db_records_updated = db.rekey_paths(path_mapping)
        except Exception as exc:
            result.errors.append(f"Could not update the SQLite index: {exc}")
            if logger:
                logger.exception("Series rename could not update SQLite paths")

    if retag_audio and not dry_run:
        for target in retag_targets:
            try:
                meta = read_audio_metadata(target)
                meta.album = new_name.strip()
                meta.series = new_name.strip()
                if db is not None and target.suffix.lower() == ".mp3":
                    apply_metadata_to_file_and_sync_db(
                        target,
                        meta,
                        db=db,
                        fields_to_write={"album", "series"},
                    )
                else:
                    write_audio_metadata(
                        target, meta, fields_to_write={"album", "series"}
                    )
                result.retagged_files.append(str(target))
            except Exception as exc:
                result.errors.append(f"Could not retag {target}: {exc}")
                if logger:
                    logger.exception("Series rename could not retag %s", target)

    if db is not None and not dry_run:
        try:
            result.series_rows_updated = db.rename_namer_series(
                old_folder, new_folder
            )
        except Exception as exc:
            result.errors.append(f"Could not update the series mapping: {exc}")
            if logger:
                logger.exception("Series rename could not update namer_series")

    return result
