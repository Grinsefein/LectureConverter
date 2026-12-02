"""Filesystem, naming, OneDrive/iCloud placeholder detection, SHA-256, and display helpers."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from chapelsound.config import (
    FILE_STATE_LABELS,
    FILE_STATE_PLAIN_LABELS,
    HASH_CHUNK_SIZE,
    MACOS_SF_DATALESS,
    WINDOWS_CLOUD_PLACEHOLDER_ATTRS,
)
from chapelsound.models import ConversionOptions

INVALID_FILENAME_CHARS = '<>:"/\\|?*'


def normalize_path(raw_path: str | Path) -> Path | None:
    """Normalize paths including ~, env vars, and mixed slashes. Returns None if empty."""
    text = os.path.expandvars(str(raw_path).strip())
    if not text:
        return None
    return Path(text).expanduser().resolve()


def common_source_root(paths: list[Path]) -> Path | None:
    """Return the deepest shared directory for a list of files, or None across drives."""
    valid = [p.resolve() for p in paths if str(p).strip()]
    if not valid:
        return None
    parents = [p if p.is_dir() else p.parent for p in valid]
    try:
        common = os.path.commonpath([str(p) for p in parents])
    except ValueError:
        return None
    return Path(common) if common else None


def safe_rel_key(wav_path: Path, source_root: Path) -> str:
    try:
        if wav_path.is_relative_to(source_root):
            rel = wav_path.relative_to(source_root).as_posix()
            return wav_path.name if rel == "." else rel
    except ValueError:
        pass
    return wav_path.name


def sanitize_filename(name: str) -> str:
    """Remove characters that are illegal in Windows/macOS/Linux filenames."""
    cleaned = "".join(
        "_" if ch in INVALID_FILENAME_CHARS or ord(ch) < 32 else ch for ch in name
    )
    cleaned = cleaned.strip().strip(".")
    return cleaned or "audio"


def format_output_stem(
    wav_path: Path,
    pattern: str,
    index: int,
    start: int,
    step: int,
    digits: int,
) -> str:
    """Build an output filename stem from a pattern.

    ``#`` is replaced by the running number, ``{name}`` by the original WAV
    stem, and ``{ext}`` by the original extension without the dot.
    """
    stem = wav_path.stem
    number = start + index * step
    number_text = f"{number:0{digits}d}" if digits > 0 else str(number)

    if pattern.strip():
        text = (
            pattern.replace("{name}", stem)
            .replace("{ext}", wav_path.suffix.lstrip("."))
            .replace("#", number_text)
        )
    else:
        text = stem

    return sanitize_filename(text)


def resolve_output_destination(
    wav_path: Path,
    source_root: Path,
    output_root: Path | None,
    options: ConversionOptions,
    index: int = 0,
) -> Path:
    """Resolve the output file path for one WAV file."""
    extension = options.output_extension
    custom = options.naming_mode == "custom"

    if custom:
        stem = format_output_stem(
            wav_path,
            options.naming_pattern,
            index,
            options.naming_start,
            options.naming_step,
            options.naming_digits,
        )
        filename = stem + extension
        if output_root is None:
            return wav_path.with_name(filename)
        return (output_root / filename).resolve()

    if output_root is None:
        return wav_path.with_suffix(extension)
    try:
        if source_root.is_dir() and wav_path.is_relative_to(source_root):
            rel_out = wav_path.relative_to(source_root).with_suffix(extension)
            return (output_root / rel_out).resolve()
    except ValueError:
        pass
    return (output_root / wav_path.with_suffix(extension).name).resolve()


def build_output_destinations(
    wav_files: list[Path],
    source_root: Path,
    output_root: Path | None,
    options: ConversionOptions,
) -> list[Path]:
    """Pre-compute destinations, auto-numbering any colliding target paths."""
    destinations: list[Path] = []
    used: set[str] = set()
    for index, wav_path in enumerate(wav_files):
        dest = resolve_output_destination(
            wav_path, source_root, output_root, options, index
        )
        base = dest
        counter = 2
        # Deduplicate collisions in both "custom" and "source" modes (e.g.
        # /dirA/sermon.wav + /dirB/sermon.wav exported into one output folder).
        while str(dest).lower() in used:
            dest = base.with_name(f"{base.stem} ({counter}){base.suffix}")
            counter += 1
        used.add(str(dest).lower())
        destinations.append(dest)
    return destinations


def resolve_mp3_destination(
    wav_path: Path, source_root: Path, output_root: Path | None
) -> Path:
    """Legacy MP3 helper kept for compatibility."""
    return resolve_output_destination(
        wav_path,
        source_root,
        output_root,
        ConversionOptions(
            source_path=source_root,
            output_path=output_root,
            output_format="mp3",
            naming_mode="source",
        ),
    )


def is_cloud_only_stat(st: os.stat_result) -> bool:
    """Detect cloud-only placeholders (OneDrive / macOS dataless) without reading content."""
    if os.name == "nt":
        attrs = int(getattr(st, "st_file_attributes", 0))
        return bool(attrs & WINDOWS_CLOUD_PLACEHOLDER_ATTRS)
    if sys.platform == "darwin":
        flags = int(getattr(st, "st_flags", 0))
        return bool(flags & MACOS_SF_DATALESS)
    return False


def is_cloud_only_path(path: Path) -> bool:
    try:
        return is_cloud_only_stat(path.stat())
    except OSError:
        return False


def compute_sha256_cancellable(
    file_path: Path,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[float], None] | None = None,
) -> str | None:
    """Compute lowercase SHA-256 hex digest in 1 MiB chunks, supporting cancellation."""
    digest = hashlib.sha256()
    try:
        total_bytes = file_path.stat().st_size
    except OSError:
        total_bytes = 0

    processed = 0
    last_fraction = -1.0
    with file_path.open("rb") as fh:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            chunk = fh.read(HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            if progress_callback is not None and total_bytes > 0:
                processed += len(chunk)
                fraction = min(1.0, processed / total_bytes)
                if fraction - last_fraction >= 0.01 or fraction >= 1.0:
                    last_fraction = fraction
                    progress_callback(fraction)
    if progress_callback is not None:
        progress_callback(1.0)
    return digest.hexdigest()


def find_wav_files(
    source_path: Path,
    logger: logging.Logger,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Walk source_path for .wav files while logging directory access errors."""
    wav_files: list[Path] = []

    def _on_walk_error(exc: OSError) -> None:
        logger.warning("Skipping inaccessible folder during scan: %s", exc)

    for root_str, dirs, files in os.walk(source_path, onerror=_on_walk_error):
        if cancel_event is not None and cancel_event.is_set():
            break
        dirs.sort()
        root_path = Path(root_str)
        for name in sorted(files):
            if not name.lower().endswith(".wav"):
                continue
            candidate = root_path / name
            try:
                if candidate.is_file():
                    wav_files.append(candidate)
            except OSError:
                continue

    return wav_files


SOURCE_AUDIO_SUFFIXES = (".wav", ".flac")


def find_source_files(
    source_path: Path,
    logger: logging.Logger,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Walk ``source_path`` for source audio files (``.wav`` or ``.flac``).

    A ``.flac`` that shares its stem with a ``.wav`` in the same folder is the
    archive of that WAV, not an additional source, so it is skipped.  This
    makes the transition to FLAC-as-source after WAV deletion automatic.
    """
    candidates: list[Path] = []

    def _on_walk_error(exc: OSError) -> None:
        logger.warning("Skipping inaccessible folder during scan: %s", exc)

    for root_str, dirs, files in os.walk(source_path, onerror=_on_walk_error):
        if cancel_event is not None and cancel_event.is_set():
            break
        dirs.sort()
        root_path = Path(root_str)
        for name in sorted(files):
            if not name.lower().endswith(SOURCE_AUDIO_SUFFIXES):
                continue
            candidate = root_path / name
            try:
                if candidate.is_file():
                    candidates.append(candidate)
            except OSError:
                continue

    wav_stems = {
        p.with_suffix("").as_posix().lower()
        for p in candidates
        if p.suffix.lower() == ".wav"
    }
    result: list[Path] = []
    for path in candidates:
        if path.suffix.lower() == ".flac":
            if path.with_suffix("").as_posix().lower() in wav_stems:
                # Lossless archive next to its still-present WAV source.
                continue
        result.append(path)
    return result


def resolve_archive_destination(
    source_path: Path,
    source_root: Path,
    output_root: Path | None,
    options: ConversionOptions,
    index: int = 0,
) -> Path:
    """Resolve the lossless FLAC destination that belongs to ``source_path``."""
    if source_path.suffix.lower() == ".flac":
        # The source itself is already the lossless archive.
        return source_path

    custom = options.naming_mode == "custom"
    if custom:
        stem = format_output_stem(
            source_path,
            options.naming_pattern,
            index,
            options.naming_start,
            options.naming_step,
            options.naming_digits,
        )
        filename = stem + ".flac"
        if output_root is None:
            return source_path.with_name(filename)
        return (output_root / filename).resolve()

    if output_root is None:
        return source_path.with_suffix(".flac")
    try:
        if source_root.is_dir() and source_path.is_relative_to(source_root):
            rel_out = source_path.relative_to(source_root).with_suffix(".flac")
            return (output_root / rel_out).resolve()
    except ValueError:
        pass
    return (output_root / source_path.with_suffix(".flac").name).resolve()


def build_archive_destinations(
    source_files: list[Path],
    source_root: Path,
    output_root: Path | None,
    options: ConversionOptions,
) -> list[Path]:
    """Pre-compute FLAC archive destinations, avoiding duplicate names."""
    destinations: list[Path] = []
    used: set[str] = set()
    for index, source_path in enumerate(source_files):
        dest = resolve_archive_destination(
            source_path, source_root, output_root, options, index
        )
        base = dest
        counter = 2
        while str(dest).lower() in used:
            dest = base.with_name(f"{base.stem} ({counter}){base.suffix}")
            counter += 1
        used.add(str(dest).lower())
        destinations.append(dest)
    return destinations


def format_bytes(size: int | None) -> str:
    if size is None or size < 0:
        return "-"
    units = ["B", "KB", "MB", "GB"]
    val = float(size)
    for unit in units:
        if val < 1024 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return f"{size} B"


def format_stats_text(stats: dict[str, int]) -> str:
    parts = [
        f"Found: {stats.get('found', 0)}",
        f"Converted: {stats.get('converted', 0)}",
        f"Skipped: {stats.get('skipped', 0)}",
    ]
    cloud_skipped = stats.get("cloud_skipped", 0)
    if cloud_skipped:
        parts.append(f"Skipped (cloud): {cloud_skipped}")
    parts.append(f"Failed: {stats.get('failed', 0)}")
    return " | ".join(parts)


def format_stats_sentence(stats: dict[str, int]) -> str:
    """Return the short, friendly progress sentence used in the Convert tab."""
    parts = [
        f"{stats.get('converted', 0)} done",
        f"{stats.get('failed', 0)} failed",
    ]
    if stats.get("skipped", 0):
        parts.append(f"{stats['skipped']} skipped")
    if stats.get("cloud_skipped", 0):
        parts.append(f"{stats['cloud_skipped']} cloud-only")
    return ", ".join(parts)


def build_preflight_summary(
    found: int,
    format_label: str,
    keep_flac: bool,
    delete_originals: bool,
) -> str:
    """Build the one-line summary shown before a conversion starts."""
    if found <= 0:
        return "Choose a source file or folder to begin."
    noun = "file" if found == 1 else "files"
    outputs = [f"{found} {format_label}"]
    if keep_flac and format_label.upper() != "FLAC":
        outputs.append(f"{found} FLAC")
    originals = "Originals will be deleted." if delete_originals else "Originals will be kept."
    return f"{found} {noun} → {' + '.join(outputs)}. {originals}"


def format_timestamp_display(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_str


def format_checksum_short(checksum: str, availability: str = "local") -> str:
    if checksum:
        return f"{checksum[:10]}…"
    if availability == "cloud_only":
        return "(cloud-only)"
    return "-"


def format_file_state_label(file_state: str) -> str:
    return FILE_STATE_LABELS.get(file_state, file_state.upper())


def format_file_state_label_plain(file_state: str) -> str:
    """Plain-language integrity state for the Library table."""
    return FILE_STATE_PLAIN_LABELS.get(file_state, file_state.replace("_", " ").title())


def natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]:
    parts = re.split(r"(\d+)", text.lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts)


def open_folder_in_file_manager(folder_path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(folder_path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(folder_path)])
    else:
        subprocess.Popen(["xdg-open", str(folder_path)])


def reveal_file_in_file_manager(target_path: Path) -> None:
    """Highlight target file in Explorer/Finder if it exists; otherwise open its parent."""
    if not target_path.exists():
        parent = target_path.parent
        if parent.exists():
            open_folder_in_file_manager(parent)
        else:
            raise FileNotFoundError(f"Neither file nor folder exists: {target_path}")
        return

    norm = os.path.normpath(str(target_path))
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{norm}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", norm])
    else:
        open_folder_in_file_manager(target_path.parent)


def _device_for_path(path: Path) -> str:
    try:
        proc = subprocess.run(
            ["df", "-P", str(path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return ""
    return lines[1].split()[0]


def eject_path(target_path: Path) -> tuple[bool, str]:
    """Unmount/eject the volume containing ``target_path``.

    Returns ``(ok, message)``.  Uses PowerShell on Windows, ``diskutil`` on
    macOS, and ``udisksctl``/``eject`` on Linux.
    """
    path = target_path.expanduser()
    if not path.exists():
        return False, f"Path does not exist: {path}"

    try:
        if os.name == "nt":
            drive = path.drive or path.anchor
            if not drive:
                return False, "Could not determine the drive to eject."
            root = drive.rstrip("\\/") + "\\"
            script = (
                "$shell = New-Object -ComObject Shell.Application; "
                f"$folder = $shell.NameSpace('{root}'); "
                "if ($null -eq $folder) { exit 2 }; "
                "$folder.Self.InvokeVerb('Eject'); "
                "Start-Sleep -Milliseconds 700"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                return False, detail or f"Windows could not eject {root}."
            return True, f"Ejected {root}"

        device = _device_for_path(path)
        if not device:
            return False, "Could not determine the mounted device."

        if sys.platform == "darwin":
            proc = subprocess.run(
                ["diskutil", "eject", device],
                capture_output=True,
                text=True,
                timeout=30,
            )
        else:
            proc = subprocess.run(
                ["udisksctl", "unmount", "-b", device],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode == 0:
                subprocess.run(
                    ["udisksctl", "power-off", "-b", device],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            else:
                proc = subprocess.run(
                    ["eject", device],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            return False, detail or f"Could not eject {device}."
        return True, f"Unmounted {device}."
    except FileNotFoundError:
        return False, "No eject command is available on this system."
    except subprocess.TimeoutExpired:
        return False, "Eject timed out."
    except Exception as exc:
        return False, str(exc)
