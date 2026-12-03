"""Configuration, constants, presets, runtime paths, logging, and settings persistence."""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import sys
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

from chapelsound.filename_regex import validate_source_regex
from chapelsound.models import AudioMetadata, AudioPreset, OutputFormat


def get_app_root_dir() -> Path:
    """Return the application root folder (PyInstaller-safe)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    here = Path(__file__).resolve()
    # src/chapelsound/config.py -> repo root is 2 levels above src/chapelsound
    candidate = here.parents[2]
    if (candidate / "src").is_dir() or (candidate / "run_chapelsound.py").is_file():
        return candidate
    return here.parent


APP_DIR = get_app_root_dir()
LEGACY_DATA_DIR = APP_DIR / "data"

MAX_LOG_WIDGET_LINES = 2000
DEFAULT_WORKERS = min(4, max(1, (os.cpu_count() or 2) // 2))
HASH_CHUNK_SIZE = 1024 * 1024  # 1 MiB

# Windows cloud-only placeholder attributes (OneDrive Files On-Demand)
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
WINDOWS_CLOUD_PLACEHOLDER_ATTRS = (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    | FILE_ATTRIBUTE_RECALL_ON_OPEN
    | FILE_ATTRIBUTE_OFFLINE
)

# macOS File Provider / cloud dataless flag
MACOS_SF_DATALESS = 0x40000000

VALID_QUALITIES = ("0", "1", "2", "3", "4", "5", "6", "7", "8")
CHANNEL_CHOICES: dict[str, int] = {
    "Mono (-ac 1)": 1,
    "Stereo (-ac 2)": 2,
    "Keep Source": 0,
}
CHANNEL_TO_LABEL = {v: k for k, v in CHANNEL_CHOICES.items()}

SAMPLE_RATE_CHOICES: dict[str, str] = {
    "Source": "source",
    "44100 Hz": "44100",
    "48000 Hz": "48000",
    "32000 Hz": "32000",
}
SAMPLE_RATE_TO_LABEL = {v: k for k, v in SAMPLE_RATE_CHOICES.items()}

# ---------------------------------------------------------------------------
# Tagging & Term Suggestions
# ---------------------------------------------------------------------------

TERM_SUGGESTIONS: tuple[str, ...] = (
    "",
    "Fall Term",
    "Winter Term",
    "Spring Term",
    "Summer Term",
)

GENRE_SUGGESTIONS: tuple[str, ...] = (
    "Lecture",
    "Sermon",
    "Speech",
    "Podcast",
    "Audiobook",
    "Seminar",
    "Worship",
    "Q&A",
)

LECTURE_HOUR_SUGGESTIONS: tuple[str, ...] = (
    "",
    "Hour 1",
    "Hour 2",
    "Hour 3",
    "Hour 4",
    "Morning Session",
    "Afternoon Session",
    "Evening Session",
    "09:00",
    "10:00",
    "11:00",
    "14:00",
    "19:00",
)

LANGUAGE_SUGGESTIONS: tuple[str, ...] = (
    "",
    "eng",
    "deu",
    "swe",
    "fra",
    "spa",
)

TRANSCRIPTION_BACKENDS: tuple[str, ...] = (
    "whisper_cpp",
    "faster_whisper",
    "openai_api",
)

TRANSCRIPTION_MODELS: tuple[str, ...] = ("tiny", "base", "small")

# ---------------------------------------------------------------------------
# Auto Namer defaults
# ---------------------------------------------------------------------------

DEFAULT_NAMER_FILENAME_REGEX = r"^REC(?P<date>\d{8})[_-]?(?P<time>\d{6})\.wav$"
DEFAULT_NAMER_TESTIMONY_MAX_SECONDS = 900
DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS = 30
DEFAULT_NAMER_MIN_KEEP_SECONDS = 60
DEFAULT_NAMER_HOUR_TOLERANCE_MIN = 20
DEFAULT_NAMER_HOUR_SLOTS: tuple[dict[str, object], ...] = (
    {"hour": 1, "alt_hour": None, "start": "09:30", "end": "10:20"},
    {"hour": 2, "alt_hour": None, "start": "10:35", "end": "11:25"},
    {"hour": 3, "alt_hour": None, "start": "11:30", "end": "12:20"},
    {"hour": 4, "alt_hour": 4, "start": "15:00", "end": "15:50"},
    {"hour": 5, "alt_hour": 5, "start": "15:55", "end": "16:45"},
    {"hour": 4, "alt_hour": 6, "start": "19:15", "end": "20:05"},
    {"hour": 5, "alt_hour": 7, "start": "20:10", "end": "21:00"},
)


def _is_valid_hhmm(value: object) -> bool:
    parts = str(value).strip().split(":")
    if len(parts) != 2:
        return False
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    return 0 <= h <= 23 and 0 <= m <= 59


def _validate_namer_hour_slots(raw: object) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        return [dict(item) for item in DEFAULT_NAMER_HOUR_SLOTS]
    validated: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            hour = int(item.get("hour"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if hour < 1:
            continue
        alt_raw = item.get("alt_hour")
        if alt_raw in (None, "", "-"):
            alt_hour: int | None = None
        else:
            try:
                alt_hour = int(alt_raw)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if alt_hour < 1:
                continue
        start_str = str(item.get("start", "")).strip()
        end_str = str(item.get("end", "")).strip()
        if not (_is_valid_hhmm(start_str) and _is_valid_hhmm(end_str)):
            continue
        validated.append(
            {
                "hour": hour,
                "alt_hour": alt_hour,
                "start": start_str,
                "end": end_str,
            }
        )
    if not validated:
        return [dict(item) for item in DEFAULT_NAMER_HOUR_SLOTS]
    return validated


def _validate_namer_regex(raw: object) -> str:
    pattern = str(raw or "").strip()
    if not pattern:
        return DEFAULT_NAMER_FILENAME_REGEX
    if validate_source_regex(pattern) is not None:
        return DEFAULT_NAMER_FILENAME_REGEX
    return pattern
# ---------------------------------------------------------------------------
# Single source of truth for file states
# ---------------------------------------------------------------------------

FILE_STATE_LABELS: dict[str, str] = {
    "ok": "OK",
    "new": "NEW",
    "cloud_only": "CLOUD-ONLY",
    "altered": "ALTERED",
    "renamed": "RENAMED",
    "renamed_pair": "RENAMED (WAV+MP3)",
    "renamed_wav_only": "RENAMED (WAV ONLY)",
    "renamed_mp3_elsewhere": "RENAMED (MP3 MOVED)",
    "renamed_away": "RENAMED / MOVED",
    "mp3_renamed": "MP3 RENAMED",
    "mp3_missing": "MP3 MISSING",
    "mp3_altered": "MP3 ALTERED",
    "missing": "MISSING",
    "inaccessible": "ERROR",
}

# Plain-language states for the main Library table; the technical labels above
# remain available in the details dialog and logs.
FILE_STATE_PLAIN_LABELS: dict[str, str] = {
    "ok": "OK",
    "new": "New",
    "cloud_only": "Cloud-only",
    "altered": "Needs re-check",
    "renamed": "Renamed",
    "renamed_pair": "Renamed (source + output)",
    "renamed_wav_only": "Renamed (source only)",
    "renamed_mp3_elsewhere": "Output moved",
    "renamed_away": "Moved / renamed",
    "mp3_renamed": "Output renamed",
    "mp3_missing": "Output missing",
    "mp3_altered": "Output needs re-check",
    "missing": "Missing",
    "inaccessible": "Unreadable",
}

RENAMED_FILE_STATES = frozenset(
    {
        "renamed",
        "renamed_pair",
        "renamed_wav_only",
        "renamed_mp3_elsewhere",
        "renamed_away",
        "mp3_renamed",
    }
)
ALTERED_FILE_STATES = frozenset({"altered", "mp3_altered"})
ALTERED_TAG_STATES = ALTERED_FILE_STATES | {"mp3_missing"}
MP3_ISSUE_FILE_STATES = frozenset(
    {
        "mp3_missing",
        "mp3_altered",
        "mp3_renamed",
        "renamed_wav_only",
        "renamed_mp3_elsewhere",
    }
)
STATE_FILTER_GROUPS: dict[str, frozenset[str]] = {
    "OK": frozenset({"ok", "new"}),
    "CLOUD-ONLY": frozenset({"cloud_only"}),
    "ALTERED": ALTERED_FILE_STATES,
    "RENAMED": RENAMED_FILE_STATES,
    "MISSING / MOVED": frozenset({"missing", "renamed_away"}),
    "MP3 ISSUE": MP3_ISSUE_FILE_STATES,
}
STATE_FILTER_NAMES: tuple[str, ...] = ("ALL", *STATE_FILTER_GROUPS)

# ---------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------

OUTPUT_FORMATS: tuple[OutputFormat, ...] = (
    OutputFormat(
        format_id="mp3",
        label="MP3 — plays almost everywhere",
        extension=".mp3",
        encoder="libmp3lame",
        quality_label="VBR quality (-q:a)",
        quality_choices=tuple(str(i) for i in range(0, 9)),
        default_quality="4",
        description=(
            "The safest choice. Every phone, car radio and old player can play it. "
            "Good for speech; bigger than Opus at the same quality."
        ),
    ),
    OutputFormat(
        format_id="opus",
        label="Opus — smallest files, best for speech",
        extension=".opus",
        encoder="libopus",
        quality_label="Bitrate (kbps)",
        quality_choices=("32", "48", "64", "96", "128", "160", "192"),
        default_quality="64",
        description=(
            "The most efficient speech format: clear voice at very small sizes. "
            "Not natively supported on Apple devices or some older players."
        ),
    ),
    OutputFormat(
        format_id="m4a",
        label="M4A / AAC — best Apple support",
        extension=".m4a",
        encoder="aac",
        quality_label="Bitrate (kbps)",
        quality_choices=("64", "96", "128", "160", "192", "256"),
        default_quality="128",
        description=(
            "AAC inside an M4A container. Plays natively on iPhone, iPad, Mac "
            "and most modern players. Larger than Opus, very widely supported."
        ),
    ),
    OutputFormat(
        format_id="ogg",
        label="OGG Vorbis — open format",
        extension=".ogg",
        encoder="libvorbis",
        quality_label="VBR quality (-q:a)",
        quality_choices=tuple(str(i) for i in range(0, 11)),
        default_quality="5",
        description=(
            "Free, open format with good quality at moderate size. Works on "
            "Android, Linux and many players, but not natively on Apple devices."
        ),
    ),
    OutputFormat(
        format_id="flac",
        label="FLAC — lossless archive",
        extension=".flac",
        encoder="flac",
        quality_label="Compression level (0–12)",
        quality_choices=tuple(str(i) for i in range(0, 13)),
        default_quality="5",
        description=(
            "Perfect, lossless copy of the audio. Much larger files, but nothing "
            "is thrown away — ideal for long-term archiving."
        ),
        lossless=True,
    ),
)

OUTPUT_FORMAT_BY_ID: dict[str, OutputFormat] = {
    f.format_id: f for f in OUTPUT_FORMATS
}
OUTPUT_FORMAT_BY_LABEL: dict[str, OutputFormat] = {
    f.label: f for f in OUTPUT_FORMATS
}
DEFAULT_OUTPUT_FORMAT = "mp3"

# Friendly quality labels shown in the Convert tab. The underlying values stored
# in settings stay the technical ffmpeg values.
QUALITY_DISPLAY_LABELS: dict[str, dict[str, str]] = {
    "mp3": {
        "0": "Best (largest)",
        "1": "Very high",
        "2": "High",
        "3": "Good",
        "4": "Good (recommended)",
        "5": "Smaller",
        "6": "Compact",
        "7": "Very small",
        "8": "Smallest",
    },
    "ogg": {
        "0": "Low",
        "1": "Low",
        "2": "Fair",
        "3": "Fair",
        "4": "Good",
        "5": "Good (recommended)",
        "6": "High",
        "7": "High",
        "8": "Very high",
        "9": "Very high",
        "10": "Best (largest)",
    },
    "opus": {
        "32": "Smallest",
        "48": "Small",
        "64": "Good (recommended)",
        "96": "High",
        "128": "Very high",
        "160": "Best",
        "192": "Maximum",
    },
    "m4a": {
        "64": "Small",
        "96": "Good",
        "128": "Good (recommended)",
        "160": "High",
        "192": "Very high",
        "256": "Best",
    },
    "flac": {
        "0": "Fastest (largest)",
        "1": "Fast",
        "2": "Fast",
        "3": "Balanced",
        "4": "Balanced",
        "5": "Balanced (recommended)",
        "6": "Smaller",
        "7": "Smaller",
        "8": "Small",
        "9": "Small",
        "10": "Smaller still",
        "11": "Tiny",
        "12": "Smallest (slowest)",
    },
}


def get_output_format(format_id: str) -> OutputFormat:
    return OUTPUT_FORMAT_BY_ID.get(format_id, OUTPUT_FORMAT_BY_ID[DEFAULT_OUTPUT_FORMAT])


# ---------------------------------------------------------------------------
# Behringer XR16 / X Air Edit Recording Presets
# ---------------------------------------------------------------------------

FFMPEG_PRESETS: tuple[AudioPreset, ...] = (
    AudioPreset(
        preset_id="basic",
        label="Sermon / speech (recommended)",
        quality="4",
        channels=1,
        sample_rate="source",
        audio_filter="",
        description=(
            "Plain, safe conversion: mono MP3 at VBR quality 4, original sample "
            "rate, no filters. This is the default in Simple Mode."
        ),
    ),
    AudioPreset(
        preset_id="lecture",
        label="Clear speech (lecture)",
        quality="4",
        channels=1,
        sample_rate="44100",
        audio_filter=(
            "highpass=f=85,"
            "acompressor=threshold=0.1:ratio=3:attack=15:release=200:makeup=2,"
            "loudnorm=I=-16:TP=-1.5:LRA=11"
        ),
        description=(
            "Mono speech from XR16 lectern/headset mics: cuts <85 Hz rumble, "
            "evens speaker phrasing, normalizes to -16 LUFS."
        ),
    ),
    AudioPreset(
        preset_id="testimony",
        label="Uneven mic levels (Q&A)",
        quality="4",
        channels=1,
        sample_rate="44100",
        audio_filter=(
            "highpass=f=90,"
            "dynaudnorm=f=150:g=15:p=0.9:m=6,"
            "loudnorm=I=-16:TP=-1.5:LRA=9"
        ),
        description=(
            "Mono dynamic leveling for passed handheld mics and quiet-to-loud "
            "speakers without clipping."
        ),
    ),
    AudioPreset(
        preset_id="worship",
        label="Music / worship (stereo)",
        quality="2",
        channels=2,
        sample_rate="48000",
        audio_filter="highpass=f=35,loudnorm=I=-14:TP=-1.0:LRA=12",
        description=(
            "High-quality stereo VBR (-q:a 2, 48 kHz) preserving band dynamics, "
            "stereo imaging, and low end."
        ),
    ),
    AudioPreset(
        preset_id="service_mix",
        label="Full service (speech + music)",
        quality="3",
        channels=2,
        sample_rate="44100",
        audio_filter=(
            "highpass=f=50,"
            "acompressor=threshold=0.08:ratio=2.2:attack=25:release=300:makeup=1.5,"
            "loudnorm=I=-16:TP=-1.5:LRA=11"
        ),
        description=(
            "Stereo balance for combined XR16 worship and preaching recordings."
        ),
    ),
    AudioPreset(
        preset_id="noisy_speech",
        label="Noisy room cleanup",
        quality="4",
        channels=1,
        sample_rate="44100",
        audio_filter=(
            "highpass=f=100,"
            "afftdn=nr=12:nf=-30,"
            "acompressor=threshold=0.1:ratio=3:attack=15:release=200:makeup=2,"
            "loudnorm=I=-16:TP=-1.5:LRA=11"
        ),
        description=(
            "Reduces steady HVAC/projector noise before compressing and normalizing voice."
        ),
    ),
    AudioPreset(
        preset_id="compact_archive",
        label="Archive only (small MP3)",
        quality="6",
        channels=1,
        sample_rate="44100",
        audio_filter="highpass=f=90,lowpass=f=12000,loudnorm=I=-16:TP=-1.5:LRA=11",
        description=(
            "Lightweight mono speech (~100 kbps VBR) ideal for fast uploads and archiving."
        ),
    ),
    AudioPreset(
        preset_id="raw_transparent",
        label="No processing (raw)",
        quality="2",
        channels=0,
        sample_rate="source",
        audio_filter="",
        description=(
            "Pure WAV-to-MP3 encode preserving original XR16 channels and mix untouched."
        ),
    ),
    AudioPreset(
        preset_id="custom",
        label="Custom settings",
        quality="4",
        channels=1,
        sample_rate="source",
        audio_filter="",
        description="Custom user-configured FFmpeg encoding parameters.",
    ),
)

PRESET_BY_ID: dict[str, AudioPreset] = {p.preset_id: p for p in FFMPEG_PRESETS}
PRESET_ID_BY_LABEL: dict[str, str] = {p.label: p.preset_id for p in FFMPEG_PRESETS}


# ---------------------------------------------------------------------------
# Runtime Paths (explicitly initialized in main(), never on import)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RuntimePaths:
    app_data_dir: Path
    log_file: Path
    db_file: Path
    settings_file: Path
    db_journal_mode: str


def _directory_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def resolve_app_data_dir(
    legacy_dir: Path = LEGACY_DATA_DIR,
) -> Path:
    """Return a writable per-user data directory outside cloud/program folders."""
    override = os.environ.get("CHAPELSOUND_DATA_DIR", "").strip()
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            candidates.append(Path(base) / "ChapelSound")
    elif sys.platform == "darwin":
        candidates.append(
            Path.home() / "Library" / "Application Support" / "ChapelSound"
        )
    else:
        base = os.environ.get("XDG_DATA_HOME", "").strip()
        candidates.append(
            (Path(base) if base else Path.home() / ".local" / "share") / "ChapelSound"
        )
    candidates.append(legacy_dir)
    for candidate in candidates:
        if _directory_is_writable(candidate):
            return candidate
    return legacy_dir


def migrate_legacy_data(
    app_data_dir: Path,
    db_file: Path,
    settings_file: Path,
    legacy_dir: Path = LEGACY_DATA_DIR,
) -> None:
    """Copy an existing in-app index/settings once into the user data folder."""
    if app_data_dir.resolve() == legacy_dir.resolve():
        return
    legacy_db = legacy_dir / "lecture_index.sqlite"
    if legacy_db.is_file() and not db_file.exists():
        try:
            db_file.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("", "-wal", "-shm"):
                source = legacy_db.with_name(legacy_db.name + suffix)
                target = db_file.with_name(db_file.name + suffix)
                if source.is_file():
                    shutil.copy2(source, target)
        except OSError:
            pass
    legacy_settings = legacy_dir / "settings.json"
    if legacy_settings.is_file() and not settings_file.exists():
        try:
            settings_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(legacy_settings, settings_file)
        except OSError:
            pass


def init_runtime_paths(migrate_legacy: bool = True) -> RuntimePaths:
    """Initialize writable runtime paths for logs, SQLite DB, and settings."""
    app_data_dir = resolve_app_data_dir()
    log_file = app_data_dir / "logs" / "lecture_converter.log"
    db_file = app_data_dir / "lecture_index.sqlite"
    settings_file = app_data_dir / "settings.json"
    journal_mode = "WAL" if app_data_dir != LEGACY_DATA_DIR else "DELETE"
    if migrate_legacy:
        migrate_legacy_data(app_data_dir, db_file, settings_file)
    return RuntimePaths(
        app_data_dir=app_data_dir,
        log_file=log_file,
        db_file=db_file,
        settings_file=settings_file,
        db_journal_mode=journal_mode,
    )


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

class GuiLogHandler(logging.Handler):
    """Pushes formatted log records into a thread-safe queue for Tkinter."""

    def __init__(self, log_queue: queue.Queue[str]) -> None:
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.log_queue.put_nowait(msg)
        except Exception:
            self.handleError(record)


def setup_logger(
    log_file_path: Path,
    gui_queue: queue.Queue[str] | None = None,
    logger_name: str = "lecture_converter",
) -> logging.Logger:
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for handler in list(logger.handlers):
        handler.close()
    logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler: RotatingFileHandler | None = None
    file_error: str | None = None
    try:
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_file_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError as exc:
        file_error = str(exc)
        if file_handler is not None:
            file_handler.close()
        file_handler = None

    if gui_queue is not None:
        gui_handler = GuiLogHandler(gui_queue)
        gui_handler.setLevel(logging.INFO)
        gui_handler.setFormatter(formatter)
        logger.addHandler(gui_handler)

    if file_handler is None:
        # File logging is best-effort: a read-only or missing data directory
        # must not prevent the application from starting.  Never fall back to
        # a console window; the in-app log pane is the user-facing log.
        if gui_queue is None:
            logger.addHandler(logging.NullHandler())
        logger.warning(
            "File logging unavailable at %s: %s", log_file_path, file_error
        )

    return logger


# ---------------------------------------------------------------------------
# Settings Persistence
# ---------------------------------------------------------------------------

def default_settings() -> dict[str, object]:
    default_preset = PRESET_BY_ID["basic"]
    return {
        "advanced_mode": False,
        "target_mode": "file",
        "background_index_enabled": True,
        "background_index_interval_seconds": 30,
        "source_path": "",
        "output_dir": "",
        "preset_id": default_preset.preset_id,
        "quality": default_preset.quality,
        "channels": default_preset.channels,
        "sample_rate": default_preset.sample_rate,
        "audio_filter": default_preset.audio_filter,
        "force": False,
        "allow_cloud_download": False,
        "left_channel_only": False,
        "workers": DEFAULT_WORKERS,
        "output_format": DEFAULT_OUTPUT_FORMAT,
        "keep_flac_archive": True,
        "flac_compression": "5",
        "archive_apply_filters": False,
        "delete_wav_after_verify": False,
        "naming_mode": "source",
        "naming_pattern": "",
        "naming_start": 1,
        "naming_step": 1,
        "naming_digits": 1,
        "show_completion_popup": True,
        "selected_files": [],
        "sort_col": "rel_key",
        "sort_reverse": False,
        "library_page_size": 50,
        "library_columns": [],
        "current_folder_only": False,
        "window_geometry": "1080x760",
        "active_tab": "recordings",
        "nav_section": "recordings",
        "log_dock_open": False,
        "log_dock_height": 160,
        "recordings_auto_scan": True,
        "recordings_auto_refresh": True,
        "recordings_auto_run": False,
        "recordings_delete_sources": False,
        "recordings_build_archive": True,
        "manual_conversion_geometry": "",
        "advanced_panel_open": False,
        "show_sha256": False,
        "confirm_delete_wav": True,
        "show_preflight": True,
        "last_browse_dir": "",
        # Legacy geometry keys are still read for migration.
        "simple_geometry": "760x350",
        "advanced_geometry": "1320x840",
        # Metadata & Sets defaults
        "embed_metadata": False,
        "active_set_id": "",
        "metadata_template": AudioMetadata().to_dict(),
        "metadata_auto_track": False,
        "metadata_autofill": True,
        "metadata_track_start": 1,
        "metadata_title_from_filename": True,
        # Audio content checker defaults
        "loudness_target_lufs": -16.0,
        "loudness_tolerance_lu": 3.0,
        # Optional transcription defaults
        "transcription_enabled": False,
        "transcription_backend": "whisper_cpp",
        "transcription_model": "tiny",
        "transcription_model_path": "",
        "transcription_whisper_cli": "",
        "transcription_language": "auto",
        "transcription_embed_in_mp3": True,
        "transcription_export_srt": False,
        "transcription_export_txt": False,
        "transcription_api_base_url": "https://api.openai.com/v1",
        "transcription_api_model": "whisper-1",
        # Auto Namer defaults
        "namer_source_dir": "",
        "namer_recordings_dir": "",
        "namer_testimony_dir": "",
        "namer_testimony_archive_dir": "",
        "namer_testimony_table": "",
        "namer_series_table": "",
        "namer_filename_regex": DEFAULT_NAMER_FILENAME_REGEX,
        "namer_testimony_max_seconds": DEFAULT_NAMER_TESTIMONY_MAX_SECONDS,
        "namer_testimony_public_days": DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS,
        "namer_min_keep_seconds": DEFAULT_NAMER_MIN_KEEP_SECONDS,
        "namer_close_on_source_disconnect": True,
        "namer_hour_slots": [dict(item) for item in DEFAULT_NAMER_HOUR_SLOTS],
        "namer_hour_tolerance_min": DEFAULT_NAMER_HOUR_TOLERANCE_MIN,
        "namer_autoopen_on_drive_insert": False,
        "namer_archive_after_copy": True,
    }


def _validated_nav_section(data: dict[str, object]) -> str:
    valid = {"recordings", "convert", "library", "tools", "settings"}
    saved = str(data.get("nav_section", "") or "")
    if saved in valid:
        return saved
    legacy = str(data.get("active_tab", "") or "")
    if legacy in {"convert", "library", "settings"}:
        return legacy
    return "recordings"


def load_settings(settings_path: Path, logger: logging.Logger) -> dict[str, object]:
    defaults = default_settings()
    default_preset = PRESET_BY_ID["basic"]
    if not settings_path.is_file():
        return defaults

    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return defaults

        raw_source = str(data.get("source_path") or data.get("source_dir") or "")
        if "channels" in data:
            channels = int(data["channels"])
            if channels not in (0, 1, 2):
                channels = 1
        elif "mono" in data:
            channels = 1 if bool(data["mono"]) else 2
        else:
            channels = default_preset.channels

        preset_id = str(data.get("preset_id", default_preset.preset_id))
        if preset_id not in PRESET_BY_ID:
            preset_id = "custom"

        output_format = str(data.get("output_format", DEFAULT_OUTPUT_FORMAT))
        if output_format not in OUTPUT_FORMAT_BY_ID:
            output_format = DEFAULT_OUTPUT_FORMAT
        fmt = OUTPUT_FORMAT_BY_ID[output_format]

        quality = str(data.get("quality", fmt.default_quality))
        if quality not in fmt.quality_choices:
            quality = fmt.default_quality

        sample_rate = str(data.get("sample_rate", default_preset.sample_rate))
        if sample_rate not in SAMPLE_RATE_TO_LABEL:
            sample_rate = "source"

        target_mode = str(data.get("target_mode", "file"))
        if target_mode not in ("file", "files", "folder"):
            target_mode = "file"

        naming_mode = str(data.get("naming_mode", "source"))
        if naming_mode not in ("source", "custom"):
            naming_mode = "source"

        def _safe_int(key: str, fallback: int, low: int, high: int) -> int:
            try:
                value = int(data.get(key, fallback))
            except (TypeError, ValueError):
                return fallback
            return max(low, min(high, value))

        def _safe_float(key: str, fallback: float, low: float, high: float) -> float:
            try:
                value = float(data.get(key, fallback))
            except (TypeError, ValueError):
                return fallback
            return max(low, min(high, value))

        raw_selected = data.get("selected_files", [])
        selected_files = (
            [str(p) for p in raw_selected if str(p).strip()]
            if isinstance(raw_selected, list)
            else []
        )

        sort_col = str(data.get("sort_col", "rel_key"))
        valid_sort_cols = {
            "rel_key",
            "status",
            "file_state",
            "wav_checksum",
            "wav_size",
            "mp3_size",
            "preset_name",
            "meta_summary",
            "updated_at",
            "notes",
        }
        if sort_col not in valid_sort_cols:
            sort_col = "rel_key"

        backend = str(data.get("transcription_backend", "whisper_cpp"))
        if backend not in TRANSCRIPTION_BACKENDS:
            backend = "whisper_cpp"
        tr_model = str(data.get("transcription_model", "tiny"))
        if tr_model not in TRANSCRIPTION_MODELS:
            tr_model = "tiny"

        meta_tpl = AudioMetadata.from_dict(
            data.get("metadata_template")
            if isinstance(data.get("metadata_template"), dict)
            else None
        )

        return {
            "advanced_mode": bool(data.get("advanced_mode", False)),
            "target_mode": target_mode,
            "background_index_enabled": bool(
                data.get("background_index_enabled", True)
            ),
            "background_index_interval_seconds": _safe_int(
                "background_index_interval_seconds", 30, 5, 3600
            ),
            "source_path": raw_source,
            "output_dir": str(data.get("output_dir", "")),
            "preset_id": preset_id,
            "quality": quality,
            "channels": channels,
            "sample_rate": sample_rate,
            "audio_filter": str(
                data.get("audio_filter", PRESET_BY_ID[preset_id].audio_filter)
            ),
            "force": bool(data.get("force", False)),
            "allow_cloud_download": bool(data.get("allow_cloud_download", False)),
            "left_channel_only": bool(data.get("left_channel_only", False)),
            "workers": _safe_int("workers", DEFAULT_WORKERS, 1, 16),
            "output_format": output_format,
            "keep_flac_archive": bool(data.get("keep_flac_archive", True)),
            "flac_compression": str(
                _safe_int("flac_compression", 5, 0, 12)
            ),
            "archive_apply_filters": bool(
                data.get("archive_apply_filters", False)
            ),
            "delete_wav_after_verify": bool(
                data.get("delete_wav_after_verify", False)
            ),
            "naming_mode": naming_mode,
            "naming_pattern": str(data.get("naming_pattern", "")),
            "naming_start": _safe_int("naming_start", 1, 0, 999999),
            "naming_step": _safe_int("naming_step", 1, 1, 10000),
            "naming_digits": _safe_int("naming_digits", 1, 1, 8),
            "show_completion_popup": bool(data.get("show_completion_popup", True)),
            "selected_files": selected_files,
            "sort_col": sort_col,
            "sort_reverse": bool(data.get("sort_reverse", False)),
            "library_page_size": _safe_int("library_page_size", 50, 1, 1000),
            "library_columns": (
                [str(col) for col in data["library_columns"] if isinstance(col, str)]
                if isinstance(data.get("library_columns"), list)
                else []
            ),
            "current_folder_only": bool(data.get("current_folder_only", False)),
            "window_geometry": str(
                data.get(
                    "window_geometry",
                    data.get("advanced_geometry", "1080x760"),
                )
            ),
            "active_tab": (
                str(data.get("active_tab", "recordings"))
                if str(data.get("active_tab", "recordings"))
                in {"convert", "recordings", "library", "log", "tools", "settings"}
                else "recordings"
            ),
            "nav_section": _validated_nav_section(data),
            "log_dock_open": bool(data.get("log_dock_open", False)),
            "log_dock_height": _safe_int("log_dock_height", 160, 80, 600),
            "recordings_auto_scan": bool(data.get("recordings_auto_scan", True)),
            "recordings_auto_refresh": bool(
                data.get("recordings_auto_refresh", True)
            ),
            "recordings_auto_run": bool(data.get("recordings_auto_run", False)),
            "recordings_delete_sources": bool(
                data.get("recordings_delete_sources", False)
            ),
            "recordings_build_archive": bool(
                data.get("recordings_build_archive", True)
            ),
            "manual_conversion_geometry": str(
                data.get("manual_conversion_geometry", "")
            ),
            "advanced_panel_open": bool(
                data.get("advanced_panel_open", data.get("advanced_mode", False))
            ),
            "show_sha256": bool(data.get("show_sha256", False)),
            "confirm_delete_wav": bool(data.get("confirm_delete_wav", True)),
            "show_preflight": bool(data.get("show_preflight", True)),
            "last_browse_dir": str(data.get("last_browse_dir", "")),
            "simple_geometry": str(data.get("simple_geometry", "760x350")),
            "advanced_geometry": str(data.get("advanced_geometry", "1320x840")),
            "embed_metadata": bool(data.get("embed_metadata", False)),
            "active_set_id": str(data.get("active_set_id", "")),
            "metadata_template": meta_tpl.to_dict(),
            "metadata_auto_track": bool(data.get("metadata_auto_track", False)),
            "metadata_autofill": bool(data.get("metadata_autofill", True)),
            "metadata_track_start": _safe_int("metadata_track_start", 1, 1, 9999),
            "metadata_title_from_filename": bool(
                data.get("metadata_title_from_filename", True)
            ),
            "loudness_target_lufs": _safe_float(
                "loudness_target_lufs", -16.0, -40.0, -5.0
            ),
            "loudness_tolerance_lu": _safe_float(
                "loudness_tolerance_lu", 3.0, 0.5, 20.0
            ),
            "transcription_enabled": bool(data.get("transcription_enabled", False)),
            "transcription_backend": backend,
            "transcription_model": tr_model,
            "transcription_model_path": str(data.get("transcription_model_path", "")),
            "transcription_whisper_cli": str(data.get("transcription_whisper_cli", "")),
            "transcription_language": str(data.get("transcription_language", "auto")),
            "transcription_embed_in_mp3": bool(
                data.get("transcription_embed_in_mp3", True)
            ),
            "transcription_export_srt": bool(
                data.get("transcription_export_srt", False)
            ),
            "transcription_export_txt": bool(
                data.get("transcription_export_txt", False)
            ),
            "transcription_api_base_url": str(
                data.get("transcription_api_base_url", "https://api.openai.com/v1")
            ),
            "transcription_api_model": str(
                data.get("transcription_api_model", "whisper-1")
            ),
            "namer_source_dir": str(data.get("namer_source_dir", "")),
            "namer_recordings_dir": str(data.get("namer_recordings_dir", "")),
            "namer_testimony_dir": str(data.get("namer_testimony_dir", "")),
            "namer_testimony_archive_dir": str(
                data.get("namer_testimony_archive_dir", "")
            ),
            "namer_testimony_table": str(data.get("namer_testimony_table", "")),
            "namer_series_table": str(data.get("namer_series_table", "")),
            "namer_filename_regex": _validate_namer_regex(
                data.get("namer_filename_regex")
            ),
            "namer_testimony_max_seconds": _safe_int(
                "namer_testimony_max_seconds",
                DEFAULT_NAMER_TESTIMONY_MAX_SECONDS,
                1,
                86400,
            ),
            "namer_testimony_public_days": _safe_int(
                "namer_testimony_public_days",
                DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS,
                0,
                36500,
            ),
            "namer_min_keep_seconds": _safe_int(
                "namer_min_keep_seconds",
                DEFAULT_NAMER_MIN_KEEP_SECONDS,
                0,
                86400,
            ),
            "namer_close_on_source_disconnect": bool(
                data.get("namer_close_on_source_disconnect", True)
            ),
            "namer_hour_slots": _validate_namer_hour_slots(
                data.get("namer_hour_slots")
            ),
            "namer_hour_tolerance_min": _safe_int(
                "namer_hour_tolerance_min",
                DEFAULT_NAMER_HOUR_TOLERANCE_MIN,
                0,
                720,
            ),
            "namer_autoopen_on_drive_insert": bool(
                data.get("namer_autoopen_on_drive_insert", False)
            ),
            "namer_archive_after_copy": bool(
                data.get("namer_archive_after_copy", True)
            ),
        }
    except Exception as exc:
        logger.warning("Could not load settings from %s: %s", settings_path, exc)
        return defaults


def save_settings(
    settings_path: Path, data: dict[str, object], logger: logging.Logger
) -> None:
    try:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = settings_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp_path.replace(settings_path)
    except Exception as exc:
        logger.warning("Could not save settings to %s: %s", settings_path, exc)
