"""Main Tkinter application window for ChapelSound LectureConverter."""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
import queue
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk
from types import TracebackType

from chapelsound.background_index import detect_source_index_changes
from chapelsound.config import (
    ALTERED_TAG_STATES,
    APP_DIR,
    CHANNEL_CHOICES,
    CHANNEL_TO_LABEL,
    DEFAULT_NAMER_MIN_KEEP_SECONDS,
    DEFAULT_OUTPUT_FORMAT,
    DEFAULT_WORKERS,
    FFMPEG_PRESETS,
    MAX_LOG_WIDGET_LINES,
    OUTPUT_FORMATS,
    OUTPUT_FORMAT_BY_LABEL,
    PRESET_BY_ID,
    PRESET_ID_BY_LABEL,
    RENAMED_FILE_STATES,
    RuntimePaths,
    SAMPLE_RATE_CHOICES,
    SAMPLE_RATE_TO_LABEL,
    STATE_FILTER_GROUPS,
    STATE_FILTER_NAMES,
    VALID_QUALITIES,
    get_output_format,
    init_runtime_paths,
    load_settings,
    save_settings,
    setup_logger,
)
from chapelsound.converter import run_conversion_job
from chapelsound.db import LectureIndexDB
from chapelsound.ffmpeg_runner import find_ffmpeg_executable
from chapelsound.fs_utils import (
    SOURCE_AUDIO_SUFFIXES,
    common_source_root,
    compute_sha256_cancellable,
    find_source_files,
    format_bytes,
    format_checksum_short,
    format_file_state_label,
    format_stats_text,
    format_timestamp_display,
    is_cloud_only_path,
    natural_sort_key,
    normalize_path,
    open_folder_in_file_manager,
    reveal_file_in_file_manager,
)
from chapelsound.gui.dialogs import (
    CompletionDialog,
    FFmpegHelpDialog,
    LectureDetailsDialog,
    NamingDialog,
    TranscriptionDialog,
)
from chapelsound.gui.loudness_dialog import LoudnessDialog
from chapelsound.gui.manual import (
    ManualDialog,
    open_manual_in_browser,
    write_manual_markdown,
)
from chapelsound.gui.metadata_dialog import (
    MetadataEditorDialog,
    SUPPORTED_TAG_EXTENSIONS,
)
from chapelsound.gui.namer_inspection import (
    NamerInspectionDialog,
    NamerSettingsDialog,
)
from chapelsound.models import (
    AlbumSet,
    AudioMetadata,
    ConversionOptions,
    OutputFormat,
    TranscriptionOptions,
)
from chapelsound.namer.executor import expire_public_testimonies
from chapelsound.namer.models import NamerConfig
from chapelsound.gui.tooltip import add_tooltip, add_tree_heading_tooltips
from chapelsound.scanner import scan_wav_files_into_index
from chapelsound.transcriber import run_transcription_job


class LectureConverterApp:
    MODE_LABELS: dict[str, str] = {
        "file": "One audio file",
        "files": "Several audio files",
        "folder": "A folder of audio files",
    }
    MODE_VALUES: dict[str, str] = {label: mode for mode, label in MODE_LABELS.items()}
    STATUS_LABELS: dict[str, str] = {
        "CONVERTED": "Done",
        "PENDING": "Waiting",
        "SKIPPED": "Skipped",
        "FAILED": "Failed",
        "MISSING": "Missing",
        "MOVED": "Moved",
    }

    COLUMN_DEFS: tuple[tuple[str, str, int, str], ...] = (
        ("rel_key", "Relative Source Path", 250, tk.W),
        ("status", "Status", 88, tk.CENTER),
        ("file_state", "Integrity / State", 145, tk.CENTER),
        ("wav_checksum", "SHA-256", 98, tk.CENTER),
        ("wav_size", "Source Size", 82, tk.E),
        ("mp3_size", "MP3 Size", 82, tk.E),
        ("preset_name", "Preset / Profile", 140, tk.W),
        ("meta_summary", "Album / Metadata", 180, tk.W),
        ("updated_at", "Updated", 135, tk.CENTER),
        ("notes", "Notes / Error", 220, tk.W),
    )

    def __init__(
        self, root: tk.Tk, runtime_paths: RuntimePaths | None = None
    ) -> None:
        self.root = root
        self.root.title("ChapelSound — Audio to MP3 + FLAC Converter")

        self.paths = runtime_paths or init_runtime_paths(migrate_legacy=True)
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.ui_queue: queue.Queue[tuple] = queue.Queue()
        self.logger = setup_logger(self.paths.log_file, self.log_queue)
        self.db = LectureIndexDB(
            self.paths.db_file,
            self.logger,
            journal_mode=self.paths.db_journal_mode,
        )
        self.settings = load_settings(self.paths.settings_file, self.logger)
        self.root.report_callback_exception = self._handle_ui_exception

        self.cancel_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.is_busy = False
        self._background_queue: queue.Queue[tuple] = queue.Queue()
        self._background_thread: threading.Thread | None = None
        self._background_cancel_event = threading.Event()
        self._background_after_id: str | None = None
        self._background_next_scan_at = 0.0
        self._background_force_check = False
        self._updating_preset_fields = False
        self._search_after_id: str | None = None
        self._poll_after_id: str | None = None
        self._progress_reset_after_id: str | None = None
        self._settings_after_id: str | None = None
        self._reposition_after_id: str | None = None
        self._namer_drive_after_id: str | None = None
        self._namer_startup_after_id: str | None = None
        self._namer_dialog: NamerInspectionDialog | None = None
        self._namer_source_was_available: bool = self._is_namer_source_available()
        self._src_root_cache_key: tuple[str, str, tuple[str, ...]] | None = None
        self._src_root_cache: Path | None = None
        self._job_started_at: float | None = None
        self._last_output_dir: Path | None = None

        self._row_cache: dict[str, dict[str, object]] = {}
        self._edit_notes_by_path: dict[str, str] = {}
        self._sets_by_label: dict[str, AlbumSet] = {}
        self._sort_col = str(self.settings["sort_col"])
        self._sort_reverse = bool(self.settings["sort_reverse"])
        self._simple_geometry = str(self.settings["simple_geometry"])
        self._advanced_geometry = str(self.settings["advanced_geometry"])

        # State Vars
        self.advanced_mode_var = tk.BooleanVar(value=bool(self.settings["advanced_mode"]))
        self.background_index_var = tk.BooleanVar(
            value=bool(self.settings.get("background_index_enabled", True))
        )
        self.background_index_interval_var = tk.StringVar(
            value=str(self.settings.get("background_index_interval_seconds", 30))
        )
        self.target_mode_var = tk.StringVar(value=str(self.settings["target_mode"]))
        self.target_mode_display_var = tk.StringVar(
            value=self.MODE_LABELS.get(
                str(self.settings["target_mode"]), self.MODE_LABELS["file"]
            )
        )
        self.show_sha_var = tk.BooleanVar(value=False)
        self._delete_confirmed = False
        self.source_path_var = tk.StringVar(value=str(self.settings["source_path"]))
        self.output_dir_var = tk.StringVar(value=str(self.settings["output_dir"]))

        preset_id = str(self.settings["preset_id"])
        preset_obj = PRESET_BY_ID.get(preset_id, PRESET_BY_ID["basic"])
        self.preset_label_var = tk.StringVar(value=preset_obj.label)
        self.preset_desc_var = tk.StringVar(value=preset_obj.description)
        self.quality_var = tk.StringVar(value=str(self.settings["quality"]))
        ch_int = int(self.settings["channels"])
        self.channels_label_var = tk.StringVar(
            value=CHANNEL_TO_LABEL.get(ch_int, "Mono (-ac 1)")
        )
        sr_val = str(self.settings["sample_rate"])
        self.sample_rate_label_var = tk.StringVar(
            value=SAMPLE_RATE_TO_LABEL.get(sr_val, "Source")
        )
        self.audio_filter_var = tk.StringVar(value=str(self.settings["audio_filter"]))
        self.force_reconvert_var = tk.BooleanVar(value=bool(self.settings["force"]))
        self.allow_cloud_var = tk.BooleanVar(
            value=bool(self.settings["allow_cloud_download"])
        )
        self.left_channel_only_var = tk.BooleanVar(
            value=bool(self.settings["left_channel_only"])
        )
        self.workers_var = tk.IntVar(value=int(self.settings["workers"]))
        self.keep_flac_var = tk.BooleanVar(
            value=bool(self.settings.get("keep_flac_archive", True))
        )
        self.delete_wav_var = tk.BooleanVar(
            value=bool(self.settings.get("delete_wav_after_verify", True))
        )
        self.archive_filters_var = tk.BooleanVar(
            value=bool(self.settings.get("archive_apply_filters", False))
        )
        self.flac_compression_var = tk.StringVar(
            value=str(self.settings.get("flac_compression", "5"))
        )

        self.selected_wav_files: list[Path] = [
            Path(p)
            for p in self.settings.get("selected_files", [])
            if Path(p).is_file()
        ]

        format_spec = get_output_format(str(self.settings["output_format"]))
        self.output_format_var = tk.StringVar(value=format_spec.label)
        self.format_description_var = tk.StringVar(value=format_spec.description)

        self.naming_mode_var = tk.StringVar(value=str(self.settings["naming_mode"]))
        self.naming_pattern_var = tk.StringVar(
            value=str(self.settings["naming_pattern"])
        )
        self.naming_start_var = tk.StringVar(value=str(self.settings["naming_start"]))
        self.naming_step_var = tk.StringVar(value=str(self.settings["naming_step"]))
        self.naming_digits_var = tk.StringVar(
            value=str(self.settings["naming_digits"])
        )
        self.naming_preview_var = tk.StringVar(value="")
        self.naming_note_var = tk.StringVar(value="")
        self.show_completion_popup_var = tk.BooleanVar(
            value=bool(self.settings["show_completion_popup"])
        )

        # Metadata & Set/Album conversion-time options
        self.embed_metadata_var = tk.BooleanVar(
            value=bool(self.settings["embed_metadata"])
        )
        self.active_set_id: str = str(self.settings["active_set_id"])
        self.active_set_label_var = tk.StringVar(value="(Template / Custom)")
        self.metadata_auto_track_var = tk.BooleanVar(
            value=bool(self.settings["metadata_auto_track"])
        )
        self.metadata_track_start = int(self.settings["metadata_track_start"])
        self.metadata_title_from_filename = bool(
            self.settings["metadata_title_from_filename"]
        )
        raw_tpl = self.settings.get("metadata_template")
        self.metadata_template: AudioMetadata = AudioMetadata.from_dict(
            raw_tpl if isinstance(raw_tpl, dict) else None
        )

        # Optional transcription options
        self.transcribe_enabled_var = tk.BooleanVar(
            value=bool(self.settings["transcription_enabled"])
        )
        self.transcription_opts = TranscriptionOptions(
            enabled=bool(self.settings["transcription_enabled"]),
            backend=str(self.settings["transcription_backend"]),
            model_name=str(self.settings["transcription_model"]),
            model_path=str(self.settings["transcription_model_path"]),
            whisper_cli_exe=str(self.settings["transcription_whisper_cli"]),
            language=str(self.settings["transcription_language"]),
            embed_in_mp3=bool(self.settings["transcription_embed_in_mp3"]),
            export_srt=bool(self.settings["transcription_export_srt"]),
            export_txt=bool(self.settings["transcription_export_txt"]),
            api_base_url=str(self.settings["transcription_api_base_url"]),
            api_key="",  # Never persisted to disk
            api_model=str(self.settings["transcription_api_model"]),
        )

        self.status_filter_var = tk.StringVar(value="ALL")
        self.state_filter_var = tk.StringVar(value="ALL")
        self.search_var = tk.StringVar(value="")
        self.current_folder_only_var = tk.BooleanVar(
            value=bool(self.settings["current_folder_only"])
        )

        self.ffmpeg_preview_var = tk.StringVar(value="")
        self.summary_var = tk.StringVar(value=format_stats_text({}))
        self.current_file_var = tk.StringVar(value="Ready")
        self.preflight_var = tk.StringVar(
            value="Choose a source file or folder to begin."
        )
        self.progress_percent_var = tk.StringVar(value="0%")
        self.progress_eta_var = tk.StringVar(value="")

        self._build_ui()
        self._attach_tooltips()
        self._build_tree_context_menu()
        self._configure_tree_tags()
        self._update_heading_indicators()
        self._refresh_set_selector()
        self._apply_mode_visibility(initial=True)
        self._bind_main_mousewheel()
        initial_format = self._current_format()
        self.format_description_var.set(initial_format.description)
        self.quality_label.configure(text=f"{initial_format.quality_label}:")
        self.quality_combo.configure(values=list(initial_format.quality_choices))
        self._update_ffmpeg_preview()
        self._update_naming_preview()
        self.refresh_index_table()

        self.source_path_var.trace_add(
            "write", lambda *_args: self._update_start_button_state()
        )
        self._update_start_button_state()

        self.root.bind("<Control-Return>", lambda _event: self.start_conversion())
        self.root.bind("<Escape>", self._on_escape)

        self.logger.info("Application started. Log file: %s", self.paths.log_file)
        self.logger.info("SQLite index database: %s", self.paths.db_file)

        ffmpeg_exe = find_ffmpeg_executable()
        if ffmpeg_exe:
            self.logger.info("Detected ffmpeg: %s", ffmpeg_exe)
        else:
            self.logger.warning(
                "ffmpeg was not found in PATH or %s. Please install ffmpeg before converting.",
                APP_DIR / "bin",
            )

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.report_callback_exception = self._report_callback_exception
        self._poll_after_id = self.root.after(100, self._poll_queues)
        self._namer_startup_after_id = self.root.after(250, self._run_startup_namer_tasks)
        self._schedule_background_tick(1500)

    def _configure_styles(self) -> None:
        """Apply a compact, readable ttk style without external themes."""
        style = ttk.Style(self.root)
        defaults = {
            "TLabel": ("TkDefaultFont", 10),
            "TButton": ("TkDefaultFont", 10),
            "TCheckbutton": ("TkDefaultFont", 10),
            "TRadiobutton": ("TkDefaultFont", 10),
            "TEntry": ("TkDefaultFont", 10),
            "TCombobox": ("TkDefaultFont", 10),
            "TSpinbox": ("TkDefaultFont", 10),
        }
        for name, (font_name, size) in defaults.items():
            style.configure(name, font=(font_name, size))
        style.configure("TLabelframe.Label", font=("TkDefaultFont", 10, "bold"))
        style.configure("TNotebook.Tab", padding=(16, 7))
        style.configure("Accent.TButton", padding=(18, 9))
        style.configure("Hint.TLabel", foreground="#555555")
        style.configure("Danger.TCheckbutton", foreground="#b00020")
        try:
            base = tkfont.nametofont("TkDefaultFont")
            if base.cget("size") < 10:
                base.configure(size=10)
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        menubar = tk.Menu(self.root)
        namer_menu = tk.Menu(menubar, tearoff=False)
        namer_menu.add_command(
            label="Open Inspection Pane…", command=self._open_namer_inspection
        )
        namer_menu.add_command(
            label="Auto Namer Settings…", command=self._open_namer_settings
        )
        namer_menu.add_separator()
        namer_menu.add_command(
            label="Expire Public Testimonies Now",
            command=lambda: self._expire_namer_testimonies_now(silent=False),
        )
        menubar.add_cascade(label="Auto Namer", menu=namer_menu)

        tools_menu = tk.Menu(menubar, tearoff=False)
        tools_menu.add_checkbutton(
            label="Monitor source folder in background",
            variable=self.background_index_var,
            command=self._on_background_index_toggle,
        )
        tools_menu.add_command(
            label="Check source folder now",
            command=self._check_source_now,
        )
        tools_menu.add_separator()
        tools_menu.add_command(
            label="Audio Content Checker…",
            accelerator="Ctrl+L",
            command=self._open_loudness_checker,
        )
        menubar.add_cascade(label="Tools", menu=tools_menu)

        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(
            label="User Manual", accelerator="F1", command=self._open_user_manual
        )
        help_menu.add_command(
            label="Keyboard Shortcuts", command=self._show_shortcuts
        )
        help_menu.add_separator()
        help_menu.add_command(
            label="Open Manual as HTML", command=self._open_manual_html
        )
        help_menu.add_command(
            label="Save Manual as Markdown…", command=self._save_manual_markdown
        )
        menubar.add_cascade(label="Help", menu=help_menu)
        self.root.configure(menu=menubar)

        self._main_canvas = tk.Canvas(
            self.root,
            highlightthickness=0,
            borderwidth=0,
            background=self.root.cget("background"),
        )
        self._main_vsb = ttk.Scrollbar(
            self.root, orient=tk.VERTICAL, command=self._main_canvas.yview
        )
        self._main_canvas.configure(yscrollcommand=self._main_vsb.set)
        self._main_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._main_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.main_frame = ttk.Frame(self._main_canvas, padding=12)
        self._main_window_id = self._main_canvas.create_window(
            (0, 0), window=self.main_frame, anchor="nw"
        )
        self.main_frame.bind("<Configure>", self._on_main_frame_configure)
        self._main_canvas.bind("<Configure>", self._on_main_canvas_configure)

        # --- Top Mode Header ---
        top_bar = ttk.Frame(self.main_frame)
        top_bar.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(top_bar, text="Convert:").pack(side=tk.LEFT, padx=(0, 6))
        self.mode_file_rb = ttk.Radiobutton(
            top_bar,
            text="One audio file",
            value="file",
            variable=self.target_mode_var,
            command=self._on_target_mode_changed,
        )
        self.mode_file_rb.pack(side=tk.LEFT, padx=(0, 10))
        self.mode_files_rb = ttk.Radiobutton(
            top_bar,
            text="Multiple audio files",
            value="files",
            variable=self.target_mode_var,
            command=self._on_target_mode_changed,
        )
        self.mode_files_rb.pack(side=tk.LEFT, padx=(0, 10))
        self.mode_folder_rb = ttk.Radiobutton(
            top_bar,
            text="All audio files in a folder",
            value="folder",
            variable=self.target_mode_var,
            command=self._on_target_mode_changed,
        )
        self.mode_folder_rb.pack(side=tk.LEFT)

        self.adv_chk = ttk.Checkbutton(
            top_bar,
            text="Advanced Mode",
            variable=self.advanced_mode_var,
            command=self._on_toggle_advanced_mode,
        )
        self.adv_chk.pack(side=tk.RIGHT)
        self.auto_namer_btn = ttk.Button(
            top_bar,
            text="Auto Namer…",
            command=self._open_namer_inspection,
        )
        self.auto_namer_btn.pack(side=tk.RIGHT, padx=(0, 10))

        # --- Section 1: Input & Output ---
        self.paths_frame = ttk.LabelFrame(
            self.main_frame, text="1. Source & Output", padding=10
        )
        self.paths_frame.pack(fill=tk.X)

        src_row = ttk.Frame(self.paths_frame)
        src_row.pack(fill=tk.X)
        self.src_label = ttk.Label(src_row, text="Source (audio):", width=14)
        self.src_label.pack(side=tk.LEFT)
        self.src_entry = ttk.Entry(src_row, textvariable=self.source_path_var)
        self.src_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        self.src_browse_file_btn = ttk.Button(
            src_row, text="File...", command=self._browse_source_file
        )
        self.src_browse_file_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.src_browse_files_btn = ttk.Button(
            src_row, text="Files…", command=self._browse_source_files
        )
        self.src_browse_files_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.src_browse_dir_btn = ttk.Button(
            src_row, text="Folder...", command=self._browse_source_dir
        )
        self.src_browse_dir_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.simple_browse_btn = ttk.Button(
            src_row, text="Choose Audio File…", command=self._browse_source_file
        )

        self.scan_btn = ttk.Button(
            src_row, text="Scan Index", command=lambda: self.start_scan(deep_verify=False)
        )
        self.deep_scan_btn = ttk.Button(
            src_row,
            text="Verify Checksums",
            command=lambda: self.start_scan(deep_verify=True),
        )
        self.open_logs_btn = ttk.Button(
            src_row, text="Open Logs", command=self._open_logs_dir
        )

        self.out_row = ttk.Frame(self.paths_frame)
        self.out_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(self.out_row, text="Output folder:", width=14).pack(side=tk.LEFT)
        self.out_entry = ttk.Entry(self.out_row, textvariable=self.output_dir_var)
        self.out_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.out_browse_btn = ttk.Button(
            self.out_row, text="Choose…", command=self._browse_output_dir
        )
        self.out_browse_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.out_clear_btn = ttk.Button(
            self.out_row, text="Same as source", command=self._clear_output_dir
        )
        self.out_clear_btn.pack(side=tk.LEFT)

        # Cloud-only handling stays visible in Simple Mode: it is a per-run
        # decision, not a technical encoder setting.
        self.cloud_row = ttk.Frame(self.paths_frame)
        self.cloud_row.pack(fill=tk.X, pady=(8, 0))
        self.cloud_chk = ttk.Checkbutton(
            self.cloud_row,
            text="Download OneDrive cloud-only files automatically",
            variable=self.allow_cloud_var,
            command=self._schedule_persist_settings,
        )
        self.cloud_chk.pack(side=tk.LEFT)
        add_tooltip(
            self.cloud_chk,
            "When enabled, cloud-only OneDrive files are downloaded without asking. "
            "When disabled, you are prompted before each download. "
            "Available in both Simple and Advanced Mode.",
        )

        # --- Section 2: Presets, Encoding & Run Controls ---
        self.ctrl_frame = ttk.LabelFrame(
            self.main_frame, text="2. Preset & Conversion", padding=10
        )
        self.ctrl_frame.pack(fill=tk.X, pady=(10, 0))

        self.preset_row = ttk.Frame(self.ctrl_frame)
        self.preset_row.pack(fill=tk.X)

        ttk.Label(self.preset_row, text="Recording Preset:", width=16).pack(side=tk.LEFT)
        self.preset_combo = ttk.Combobox(
            self.preset_row,
            textvariable=self.preset_label_var,
            values=[p.label for p in FFMPEG_PRESETS],
            width=36,
            state="readonly",
        )
        self.preset_combo.pack(side=tk.LEFT, padx=(0, 12))
        self.preset_combo.bind("<<ComboboxSelected>>", self._on_preset_selected)

        self.desc_row = ttk.Frame(self.ctrl_frame)
        self.desc_row.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(self.desc_row, textvariable=self.preset_desc_var).pack(side=tk.LEFT)

        self.action_row = ttk.Frame(self.ctrl_frame)
        self.action_row.pack(fill=tk.X, pady=(8, 0))
        self.start_btn = ttk.Button(
            self.action_row, text="Start Conversion", command=self.start_conversion
        )
        self.start_btn.pack(side=tk.RIGHT)

        self.cancel_btn = ttk.Button(
            self.action_row,
            text="Cancel",
            command=self.cancel_job,
            state=tk.DISABLED,
        )
        self.cancel_btn.pack(side=tk.RIGHT, padx=(0, 8))

        self.simple_names_btn = ttk.Button(
            self.action_row, text="File names…", command=self._open_naming_dialog
        )

        self.simple_info_label = ttk.Label(
            self.ctrl_frame,
            text="Standard MP3 (mono, quality 4, no filters). "
            "MP3s and FLACs are saved next to each source.",
        )

        # Advanced Encoding Sub-panel
        self.adv_enc_frame = ttk.Frame(self.ctrl_frame)

        enc_row0 = ttk.Frame(self.adv_enc_frame)
        enc_row0.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(enc_row0, text="Output format:", width=16).pack(side=tk.LEFT)
        self.format_combo = ttk.Combobox(
            enc_row0,
            textvariable=self.output_format_var,
            values=[f.label for f in OUTPUT_FORMATS],
            width=38,
            state="readonly",
        )
        self.format_combo.pack(side=tk.LEFT, padx=(0, 12))
        self.format_combo.bind("<<ComboboxSelected>>", self._on_format_selected)
        ttk.Label(enc_row0, textvariable=self.format_description_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        enc_row1 = ttk.Frame(self.adv_enc_frame)
        enc_row1.pack(fill=tk.X, pady=(6, 0))

        self.quality_label = ttk.Label(enc_row1, text="VBR quality (-q:a):")
        self.quality_label.pack(side=tk.LEFT)
        self.quality_combo = ttk.Combobox(
            enc_row1,
            textvariable=self.quality_var,
            values=list(VALID_QUALITIES),
            width=4,
            state="readonly",
        )
        self.quality_combo.pack(side=tk.LEFT, padx=(6, 12))
        self.quality_combo.bind("<<ComboboxSelected>>", self._on_manual_encoding_change)

        ttk.Label(enc_row1, text="Channels:").pack(side=tk.LEFT)
        self.channels_combo = ttk.Combobox(
            enc_row1,
            textvariable=self.channels_label_var,
            values=list(CHANNEL_CHOICES.keys()),
            width=14,
            state="readonly",
        )
        self.channels_combo.pack(side=tk.LEFT, padx=(6, 12))
        self.channels_combo.bind("<<ComboboxSelected>>", self._on_manual_encoding_change)

        ttk.Label(enc_row1, text="Sample Rate:").pack(side=tk.LEFT)
        self.sample_rate_combo = ttk.Combobox(
            enc_row1,
            textvariable=self.sample_rate_label_var,
            values=list(SAMPLE_RATE_CHOICES.keys()),
            width=10,
            state="readonly",
        )
        self.sample_rate_combo.pack(side=tk.LEFT, padx=(6, 12))
        self.sample_rate_combo.bind(
            "<<ComboboxSelected>>", self._on_manual_encoding_change
        )

        ttk.Label(enc_row1, text="Workers:").pack(side=tk.LEFT)
        self.workers_spin = ttk.Spinbox(
            enc_row1,
            from_=1,
            to=16,
            textvariable=self.workers_var,
            width=4,
            state="readonly",
            command=self._schedule_persist_settings,
        )
        self.workers_spin.pack(side=tk.LEFT, padx=(6, 14))
        # Bug Fix #6: persist workers edits via typing or focus out as well
        self.workers_spin.bind("<KeyRelease>", lambda _e: self._schedule_persist_settings())
        self.workers_spin.bind("<FocusOut>", lambda _e: self._schedule_persist_settings())

        self.force_chk = ttk.Checkbutton(
            enc_row1,
            text="Force re-convert",
            variable=self.force_reconvert_var,
            command=self._schedule_persist_settings,
        )
        self.force_chk.pack(side=tk.LEFT, padx=(0, 10))

        self.left_only_chk = ttk.Checkbutton(
            enc_row1,
            text="Left channel only",
            variable=self.left_channel_only_var,
            command=self._on_manual_encoding_change,
        )
        self.left_only_chk.pack(side=tk.LEFT, padx=(10, 0))

        archive_row = ttk.Frame(self.adv_enc_frame)
        archive_row.pack(fill=tk.X, pady=(6, 0))
        self.keep_flac_chk = ttk.Checkbutton(
            archive_row,
            text="Keep lossless FLAC archive",
            variable=self.keep_flac_var,
            command=self._schedule_persist_settings,
        )
        self.keep_flac_chk.pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(archive_row, text="FLAC level:").pack(side=tk.LEFT)
        self.flac_level_spin = ttk.Spinbox(
            archive_row,
            from_=0,
            to=12,
            width=4,
            textvariable=self.flac_compression_var,
            command=self._schedule_persist_settings,
        )
        self.flac_level_spin.pack(side=tk.LEFT, padx=(4, 14))
        self.delete_wav_chk = ttk.Checkbutton(
            archive_row,
            text="Delete source WAV after both outputs verify",
            variable=self.delete_wav_var,
            command=self._schedule_persist_settings,
        )
        self.delete_wav_chk.pack(side=tk.LEFT, padx=(0, 12))
        self.archive_filters_chk = ttk.Checkbutton(
            archive_row,
            text="Apply speech filters to FLAC too",
            variable=self.archive_filters_var,
            command=self._schedule_persist_settings,
        )
        self.archive_filters_chk.pack(side=tk.LEFT)

        monitor_row = ttk.Frame(self.adv_enc_frame)
        monitor_row.pack(fill=tk.X, pady=(6, 0))
        self.background_index_chk = ttk.Checkbutton(
            monitor_row,
            text="Monitor source folder in background",
            variable=self.background_index_var,
            command=self._on_background_index_toggle,
        )
        self.background_index_chk.pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(monitor_row, text="Check every (s):").pack(side=tk.LEFT)
        self.background_index_interval_spin = ttk.Spinbox(
            monitor_row,
            from_=5,
            to=3600,
            width=6,
            textvariable=self.background_index_interval_var,
            command=self._on_background_interval_change,
        )
        self.background_index_interval_spin.pack(side=tk.LEFT, padx=(4, 12))
        self.background_index_interval_spin.bind(
            "<KeyRelease>", lambda _e: self._on_background_interval_change()
        )
        self.background_index_interval_spin.bind(
            "<FocusOut>", lambda _e: self._on_background_interval_change()
        )

        # Tooltips are attached here, once every referenced widget exists.
        add_tooltip(self.start_btn, "Start converting selected files (Ctrl+Enter)")
        add_tooltip(self.cancel_btn, "Cancel the currently running conversion job")
        add_tooltip(self.workers_spin, "Number of parallel conversion worker threads")
        add_tooltip(
            self.force_chk,
            "Re-encode files even if a valid MP3 companion already exists",
        )
        add_tooltip(
            self.keep_flac_chk,
            "Keep a verified lossless FLAC master next to each MP3",
        )
        add_tooltip(
            self.flac_level_spin,
            "FLAC compression level (0 = fastest, 5 = default, 12 = smallest)",
        )
        add_tooltip(
            self.delete_wav_chk,
            "Delete the source WAV only after both MP3 and FLAC pass verification",
        )
        add_tooltip(
            self.archive_filters_chk,
            "Apply speech/audio filters to the FLAC master as well (default off)",
        )
        add_tooltip(
            self.background_index_chk,
            "Continuously detect new or changed source files and update the index "
            "while the app is running",
        )
        add_tooltip(
            self.background_index_interval_spin,
            "How often the background monitor checks the source folder (seconds)",
        )

        enc_row2 = ttk.Frame(self.adv_enc_frame)
        enc_row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(enc_row2, text="FFmpeg -af Filter:", width=16).pack(side=tk.LEFT)
        self.af_entry = ttk.Entry(enc_row2, textvariable=self.audio_filter_var)
        self.af_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        self.af_entry.bind("<KeyRelease>", self._on_manual_encoding_change)

        enc_row3 = ttk.Frame(self.adv_enc_frame)
        enc_row3.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(enc_row3, text="FFmpeg Args:", width=16).pack(side=tk.LEFT)
        ttk.Label(enc_row3, textvariable=self.ffmpeg_preview_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(
            enc_row3,
            text="What do these mean?",
            command=self._show_ffmpeg_help,
        ).pack(side=tk.RIGHT, padx=(8, 0))

        # --- Metadata, Sets/Terms & Transcription Bar ---
        meta_bar = ttk.LabelFrame(
            self.adv_enc_frame,
            text="MP3 Metadata, Sets / Terms & Optional Transcription",
            padding=8,
        )
        meta_bar.pack(fill=tk.X, pady=(8, 0))

        self.embed_meta_chk = ttk.Checkbutton(
            meta_bar,
            text="Embed MP3 tags on convert",
            variable=self.embed_metadata_var,
            command=self._schedule_persist_settings,
        )
        self.embed_meta_chk.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(meta_bar, text="Set / Album:").pack(side=tk.LEFT)
        self.active_set_combo = ttk.Combobox(
            meta_bar,
            textvariable=self.active_set_label_var,
            width=26,
            state="readonly",
        )
        self.active_set_combo.pack(side=tk.LEFT, padx=(4, 10))
        self.active_set_combo.bind("<<ComboboxSelected>>", self._on_active_set_changed)

        self.auto_track_chk = ttk.Checkbutton(
            meta_bar,
            text="Auto Track # (1/N…)",
            variable=self.metadata_auto_track_var,
            command=self._schedule_persist_settings,
        )
        self.auto_track_chk.pack(side=tk.LEFT, padx=(0, 10))

        self.edit_tags_btn = ttk.Button(
            meta_bar,
            text="Edit MP3 Tags & Sets…",
            command=self._open_metadata_editor,
        )
        self.edit_tags_btn.pack(side=tk.LEFT, padx=(0, 14))

        self.transcribe_chk = ttk.Checkbutton(
            meta_bar,
            text="Transcribe after convert",
            variable=self.transcribe_enabled_var,
            command=self._schedule_persist_settings,
        )
        self.transcribe_chk.pack(side=tk.LEFT, padx=(0, 6))

        self.transcribe_cfg_btn = ttk.Button(
            meta_bar,
            text="Transcription…",
            command=self._open_transcription_settings,
        )
        self.transcribe_cfg_btn.pack(side=tk.LEFT)

        # --- Output naming panel (advanced mode) ---
        self.naming_frame = ttk.LabelFrame(
            self.adv_enc_frame, text="Output file names", padding=8
        )
        self.naming_frame.pack(fill=tk.X, pady=(8, 0))

        naming_mode_row = ttk.Frame(self.naming_frame)
        naming_mode_row.pack(fill=tk.X)
        source_naming_rb = ttk.Radiobutton(
            naming_mode_row,
            text="Same as source (sermon.wav → sermon.mp3)",
            value="source",
            variable=self.naming_mode_var,
            command=self._on_naming_changed,
        )
        source_naming_rb.pack(side=tk.LEFT, padx=(0, 16))
        add_tooltip(
            source_naming_rb,
            "Keep the source filename and only change the extension.",
        )
        custom_naming_rb = ttk.Radiobutton(
            naming_mode_row,
            text="Custom pattern",
            value="custom",
            variable=self.naming_mode_var,
            command=self._on_naming_changed,
        )
        custom_naming_rb.pack(side=tk.LEFT)
        add_tooltip(
            custom_naming_rb,
            "Build output names from the pattern below (number + {{name}}).",
        )

        naming_row = ttk.Frame(self.naming_frame)
        naming_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(naming_row, text="Pattern:", width=10).pack(side=tk.LEFT)
        self.naming_pattern_entry = ttk.Entry(
            naming_row, textvariable=self.naming_pattern_var
        )
        self.naming_pattern_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.naming_pattern_entry.bind("<KeyRelease>", self._on_naming_changed)
        ttk.Label(
            naming_row,
            text="Use # for the number, {name} for the original name.",
        ).pack(side=tk.LEFT)

        naming_num_row = ttk.Frame(self.naming_frame)
        naming_num_row.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(naming_num_row, text="Start at:").pack(side=tk.LEFT)
        self.naming_start_spin = ttk.Spinbox(
            naming_num_row,
            from_=0,
            to=999999,
            textvariable=self.naming_start_var,
            width=8,
            command=self._on_naming_changed,
        )
        self.naming_start_spin.pack(side=tk.LEFT, padx=(4, 14))
        ttk.Label(naming_num_row, text="Step:").pack(side=tk.LEFT)
        self.naming_step_spin = ttk.Spinbox(
            naming_num_row,
            from_=1,
            to=10000,
            textvariable=self.naming_step_var,
            width=6,
            command=self._on_naming_changed,
        )
        self.naming_step_spin.pack(side=tk.LEFT, padx=(4, 14))
        ttk.Label(naming_num_row, text="Digits (zero-pad):").pack(side=tk.LEFT)
        self.naming_digits_spin = ttk.Spinbox(
            naming_num_row,
            from_=1,
            to=8,
            textvariable=self.naming_digits_var,
            width=4,
            command=self._on_naming_changed,
        )
        self.naming_digits_spin.pack(side=tk.LEFT, padx=(4, 14))

        # Bug Fix #6: persist naming spinbox edits on typing and focus-out
        for spin in (
            self.naming_start_spin,
            self.naming_step_spin,
            self.naming_digits_spin,
        ):
            spin.bind("<KeyRelease>", self._on_naming_changed)
            spin.bind("<FocusOut>", self._on_naming_changed)

        preview_row = ttk.Frame(self.naming_frame)
        preview_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(preview_row, text="Preview:", width=10).pack(side=tk.LEFT)
        self.naming_preview_entry = ttk.Entry(
            preview_row,
            textvariable=self.naming_preview_var,
            state="readonly",
        )
        self.naming_preview_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.naming_note_label = ttk.Label(
            self.naming_frame,
            textvariable=self.naming_note_var,
            foreground="#b00020",
        )
        self.naming_note_label.pack(fill=tk.X, pady=(4, 0))

        # --- Section 3: Progress & Stats ---
        self.prog_frame = ttk.LabelFrame(
            self.main_frame, text="3. Progress", padding=10
        )
        self.prog_frame.pack(fill=tk.X, pady=(10, 0))

        self.progress_bar = ttk.Progressbar(
            self.prog_frame, mode="determinate", maximum=100, value=0
        )
        self.progress_bar.pack(fill=tk.X)

        info_row = ttk.Frame(self.prog_frame)
        info_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(info_row, textvariable=self.current_file_var, anchor=tk.W).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Label(
            info_row, textvariable=self.progress_percent_var, width=8, anchor=tk.E
        ).pack(side=tk.RIGHT)

        stats_row = ttk.Frame(self.prog_frame)
        stats_row.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(stats_row, textvariable=self.summary_var).pack(side=tk.LEFT)
        self.open_output_btn = ttk.Button(
            stats_row,
            text="Open Output Folder",
            command=self._open_last_output,
            state=tk.DISABLED,
        )
        self.open_output_btn.pack(side=tk.RIGHT)
        ttk.Label(
            stats_row, textvariable=self.progress_eta_var, anchor=tk.E
        ).pack(side=tk.RIGHT, padx=(0, 10))

        popup_row = ttk.Frame(self.prog_frame)
        popup_row.pack(fill=tk.X, pady=(4, 0))
        self.show_popup_chk = ttk.Checkbutton(
            popup_row,
            text="Show completion pop-up",
            variable=self.show_completion_popup_var,
            command=self._persist_settings,
        )
        self.show_popup_chk.pack(side=tk.LEFT)

        # --- Section 4: Advanced Split View (SQLite Index + Persistent Log) ---
        self.adv_paned = ttk.PanedWindow(self.main_frame, orient=tk.VERTICAL)

        index_pane = ttk.LabelFrame(
            self.adv_paned,
            text="4. SQLite Lecture Index (right-click for actions, double-click for details)",
            padding=8,
        )
        self.adv_paned.add(index_pane, weight=3)

        filter_row = ttk.Frame(index_pane)
        filter_row.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(filter_row, text="Status:").pack(side=tk.LEFT)
        status_combo = ttk.Combobox(
            filter_row,
            textvariable=self.status_filter_var,
            values=[
                "ALL",
                "CONVERTED",
                "PENDING",
                "SKIPPED",
                "FAILED",
                "MISSING",
                "MOVED",
            ],
            width=11,
            state="readonly",
        )
        status_combo.pack(side=tk.LEFT, padx=(4, 10))
        add_tooltip(
            status_combo,
            "Filter index rows by processing status.",
        )
        status_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self.refresh_index_table()
        )

        ttk.Label(filter_row, text="State:").pack(side=tk.LEFT)
        state_combo = ttk.Combobox(
            filter_row,
            textvariable=self.state_filter_var,
            values=list(STATE_FILTER_NAMES),
            width=15,
            state="readonly",
        )
        state_combo.pack(side=tk.LEFT, padx=(4, 10))
        add_tooltip(
            state_combo,
            "Filter by integrity state (OK, changed, cloud-only, inaccessible).",
        )
        state_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self.refresh_index_table()
        )

        ttk.Label(filter_row, text="Filter:").pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(
            filter_row, textvariable=self.search_var, width=26
        )
        self.search_entry.pack(side=tk.LEFT, padx=(4, 6))
        self.search_entry.bind("<KeyRelease>", self._on_search_key_release)

        ttk.Button(
            filter_row, text="Reset Filter", command=self._clear_search
        ).pack(side=tk.LEFT, padx=(0, 6))

        self.current_folder_chk = ttk.Checkbutton(
            filter_row,
            text="Only current source folder",
            variable=self.current_folder_only_var,
            command=self._on_current_folder_filter_changed,
        )
        self.current_folder_chk.pack(side=tk.LEFT, padx=(0, 6))

        self.clear_db_btn = ttk.Button(
            filter_row, text="Clear Index DB", command=self._reset_index
        )
        self.clear_db_btn.pack(side=tk.RIGHT)

        self.clean_missing_btn = ttk.Button(
            filter_row,
            text="Clean Missing/Moved",
            command=self._clean_missing_and_moved,
        )
        self.clean_missing_btn.pack(side=tk.RIGHT, padx=(0, 6))

        table_container = ttk.Frame(index_pane)
        table_container.pack(fill=tk.BOTH, expand=True)
        table_container.columnconfigure(0, weight=1)
        table_container.rowconfigure(0, weight=1)

        columns = tuple(c[0] for c in self.COLUMN_DEFS)
        self.tree = ttk.Treeview(
            table_container,
            columns=columns,
            show="headings",
            selectmode="extended",
            height=9,
        )
        for col, text, w, anc in self.COLUMN_DEFS:
            self.tree.heading(
                col, text=text, command=lambda c=col: self._sort_by_column(c)
            )
            self.tree.column(col, width=w, minwidth=65, anchor=anc)

        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        if sys.platform == "darwin":
            self.tree.bind("<Button-2>", self._on_tree_right_click)
            self.tree.bind("<Control-Button-1>", self._on_tree_right_click)
        self.tree.bind("<Return>", lambda _e: self._ctx_inspect_selected())
        self.tree.bind("<Delete>", lambda _e: self._ctx_remove_selected())
        self.tree.bind("<Control-a>", self._on_select_all_rows)
        self.tree.bind("<Control-A>", self._on_select_all_rows)

        self.root.bind("<F5>", lambda _e: self._on_f5_scan())
        self.root.bind("<Control-f>", self._on_ctrl_f_focus)
        self.root.bind("<Control-F>", self._on_ctrl_f_focus)
        self.root.bind("<F1>", lambda _e: self._open_user_manual())
        self.root.bind("<Control-o>", lambda _e: self._browse_source_files())
        self.root.bind("<Control-O>", lambda _e: self._browse_source_dir())
        self.root.bind("<Control-comma>", lambda _e: self._open_namer_settings())
        self.root.bind("<Control-l>", lambda _e: self._open_loudness_checker())
        self.root.bind("<Control-L>", lambda _e: self._open_loudness_checker())

        ysb = ttk.Scrollbar(
            table_container, orient=tk.VERTICAL, command=self.tree.yview
        )
        xsb = ttk.Scrollbar(
            table_container, orient=tk.HORIZONTAL, command=self.tree.xview
        )
        self.tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")

        log_pane = ttk.LabelFrame(
            self.adv_paned,
            text=f"5. Persistent Log ({self.paths.log_file.name})",
            padding=8,
        )
        self.adv_paned.add(log_pane, weight=2)

        log_toolbar = ttk.Frame(log_pane)
        log_toolbar.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(
            log_toolbar, text="Copy Log View", command=self._copy_log_view
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            log_toolbar, text="Clear Log View", command=self._clear_log_view
        ).pack(side=tk.LEFT)

        log_container = ttk.Frame(log_pane)
        log_container.pack(fill=tk.BOTH, expand=True)
        log_container.columnconfigure(0, weight=1)
        log_container.rowconfigure(0, weight=1)

        log_font = ("Consolas", 9) if os.name == "nt" else ("TkFixedFont", 9)
        self.log_text = tk.Text(
            log_container, height=7, wrap=tk.NONE, state=tk.DISABLED, font=log_font
        )
        log_ysb = ttk.Scrollbar(
            log_container, orient=tk.VERTICAL, command=self.log_text.yview
        )
        log_xsb = ttk.Scrollbar(
            log_container, orient=tk.HORIZONTAL, command=self.log_text.xview
        )
        self.log_text.configure(yscrollcommand=log_ysb.set, xscrollcommand=log_xsb.set)

        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_ysb.grid(row=0, column=1, sticky="ns")
        log_xsb.grid(row=1, column=0, sticky="ew")

    def _attach_tooltips(self) -> None:
        """Attach inline help to the controls that still lack a tooltip."""
        hints: tuple[tuple[object, str], ...] = (
            (
                self.src_entry,
                "Path to a single audio file, a file list, or a folder of WAVs. "
                "You can also drag files onto the window.",
            ),
            (self.src_browse_file_btn, "Choose one audio file to convert."),
            (self.src_browse_files_btn, "Choose several audio files to convert."),
            (self.src_browse_dir_btn, "Choose a folder and scan it for WAV files."),
            (
                self.simple_browse_btn,
                "Choose a file, files, or folder. Drag-and-drop also works.",
            ),
            (self.scan_btn, "Rescan the current source and refresh the index."),
            (
                self.deep_scan_btn,
                "Recompute SHA-256 checksums for every indexed file (slower).",
            ),
            (self.open_logs_btn, "Open the folder that contains the log files."),
            (
                self.out_entry,
                "Destination folder. Leave empty to write MP3/FLAC next to the source.",
            ),
            (self.out_browse_btn, "Choose the destination folder."),
            (self.out_clear_btn, "Clear the output path and write next to the source."),
            (
                self.preset_combo,
                "Ready-made encoder settings. Start here; change the details only if needed.",
            ),
            (
                self.format_combo,
                "Output audio format. MP3 is the default for lectures.",
            ),
            (
                self.quality_combo,
                "Encoder quality/size trade-off. 4 is a good speech default.",
            ),
            (
                self.channels_combo,
                "Stereo, mono, or a single channel. Mono is smaller for one speaker.",
            ),
            (
                self.sample_rate_combo,
                "Audio sample rate. Use Preserve unless the recorder needs resampling.",
            ),
            (
                self.left_only_chk,
                "Keep only the left input channel and copy it to both outputs.",
            ),
            (
                self.af_entry,
                "Optional FFmpeg audio filter, e.g. speech cleanup or dynamics.",
            ),
            (
                self.embed_meta_chk,
                "Write speaker, series, term, track and other tags into the MP3.",
            ),
            (
                self.active_set_combo,
                "Album/set template used for tags. Choose Template for manual values.",
            ),
            (
                self.auto_track_chk,
                "Number tracks automatically as 1/N inside the album/set.",
            ),
            (self.edit_tags_btn, "Edit tags and album-set templates before converting."),
            (
                self.transcribe_chk,
                "Run speech-to-text after each conversion (slow, needs faster-whisper).",
            ),
            (
                self.transcribe_cfg_btn,
                "Choose the transcription model, language and memory limits.",
            ),
            (
                self.naming_pattern_entry,
                "Custom output name. # is the number and {name} is the source name.",
            ),
            (self.naming_start_spin, "First number used in the custom name."),
            (self.naming_step_spin, "Increment between consecutive custom names."),
            (self.naming_digits_spin, "Zero-pad width, e.g. 3 gives 001, 002, 003."),
            (
                self.naming_preview_entry,
                "Preview of the current custom naming pattern.",
            ),
            (
                self.open_output_btn,
                "Open the folder that received the most recent conversion.",
            ),
            (
                self.show_popup_chk,
                "Show a completion dialog with counts after each conversion job.",
            ),
            (
                self.search_entry,
                "Filter the index by path, status, notes or metadata (Ctrl+F).",
            ),
            (
                self.current_folder_chk,
                "Show only index rows that belong to the current source folder.",
            ),
            (self.clear_db_btn, "Remove every record from the SQLite index (asks first)."),
            (
                self.clean_missing_btn,
                "Remove index rows whose files no longer exist or were moved.",
            ),
            (
                self.log_text,
                "Application log. Errors and the reason for each skip/failure appear here.",
            ),
        )
        for widget, text in hints:
            add_tooltip(widget, text)  # type: ignore[arg-type]

        add_tree_heading_tooltips(
            self.tree,
            {
                "rel_key": "Source file path relative to the source folder.",
                "status": "Index status: converted, skipped, pending, failed, missing or moved.",
                "file_state": "Integrity state, including checksum changes and cloud-only files.",
                "wav_checksum": "SHA-256 of the source; detects files that changed on disk.",
                "wav_size": "Source file size.",
                "mp3_size": "Converted output file size.",
                "preset_name": "Encoder preset/profile used for this file.",
                "meta_summary": "Album, term and speaker summary read from the tags.",
                "updated_at": "When this index record was last updated.",
                "notes": "Notes or the last error. Double-click the row for full details.",
            },
        )

    def _build_tree_context_menu(self) -> None:
        self.tree_menu = tk.Menu(self.root, tearoff=0)
        self.tree_menu.add_command(
            label="Convert Selected File(s)",
            command=lambda: self._ctx_convert_selected(force=False),
        )
        self.tree_menu.add_command(
            label="Force Re-Convert Selected",
            command=lambda: self._ctx_convert_selected(force=True),
        )
        self.tree_menu.add_command(
            label="Edit MP3 Metadata / Add to Set…",
            command=self._ctx_edit_metadata,
        )
        self.tree_menu.add_command(
            label="Transcribe & Embed Transcript…",
            command=self._ctx_transcribe_selected,
        )
        self.tree_menu.add_command(
            label="Rename Old MP3 to Match Source",
            command=self._ctx_rename_matched_mp3,
        )
        self.tree_menu.add_separator()
        self.tree_menu.add_command(
            label="Compute / Verify SHA-256 Checksum",
            command=lambda: self._ctx_refresh_selected(deep_verify=True),
        )
        self.tree_menu.add_command(
            label="Refresh Status",
            command=lambda: self._ctx_refresh_selected(deep_verify=False),
        )
        self.tree_menu.add_command(
            label="Inspect Details...",
            command=self._ctx_inspect_selected,
        )
        self.tree_menu.add_separator()
        self.tree_menu.add_command(
            label="Reveal Source in File Manager",
            command=self._ctx_reveal_wav,
        )
        self.tree_menu.add_command(
            label="Reveal MP3 in File Manager",
            command=self._ctx_reveal_mp3,
        )

        self.copy_submenu = tk.Menu(self.tree_menu, tearoff=0)
        self.copy_submenu.add_command(
            label="Copy Source Path",
            command=lambda: self._ctx_copy_field("wav_path"),
        )
        self.copy_submenu.add_command(
            label="Copy MP3 Path",
            command=lambda: self._ctx_copy_field("mp3_path"),
        )
        self.copy_submenu.add_command(
            label="Copy Source SHA-256",
            command=lambda: self._ctx_copy_field("wav_checksum"),
        )
        self.copy_submenu.add_command(
            label="Copy Notes / Error",
            command=lambda: self._ctx_copy_field("error_or_notes"),
        )
        self.tree_menu.add_cascade(label="Copy", menu=self.copy_submenu)

        self.tree_menu.add_separator()
        self.tree_menu.add_command(
            label="Mark as Pending",
            command=self._ctx_mark_pending,
        )
        self.tree_menu.add_command(
            label="Remove Entry from Index",
            command=self._ctx_remove_selected,
        )

    def _configure_tree_tags(self) -> None:
        is_dark = False
        try:
            bg = ttk.Style().lookup("Treeview", "background")
            if bg:
                r, g, b = self.root.winfo_rgb(bg)
                luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 65535.0
                is_dark = luminance < 0.5
        except Exception:
            is_dark = False

        if is_dark:
            self.tree.tag_configure("converted", foreground="#7ee787")
            self.tree.tag_configure("failed", foreground="#ff7b72")
            self.tree.tag_configure("skipped", foreground="#8b949e")
            self.tree.tag_configure("pending", foreground="#d29922")
            self.tree.tag_configure("cloud_only", foreground="#79c0ff")
            self.tree.tag_configure("altered", foreground="#ffa657")
            self.tree.tag_configure("renamed", foreground="#d2a8ff")
            self.tree.tag_configure("missing", foreground="#ff7b72")
            self.tree.tag_configure("moved", foreground="#8b949e")
        else:
            self.tree.tag_configure("converted", foreground="#1b6e1b")
            self.tree.tag_configure("failed", foreground="#b00020")
            self.tree.tag_configure("skipped", foreground="#5c636a")
            self.tree.tag_configure("pending", foreground="#9a6700")
            self.tree.tag_configure("cloud_only", foreground="#0550ae")
            self.tree.tag_configure("altered", foreground="#bc4c00")
            self.tree.tag_configure("renamed", foreground="#6f42c1")
            self.tree.tag_configure("missing", foreground="#b00020")
            self.tree.tag_configure("moved", foreground="#6e7781")

    def _on_main_frame_configure(self, _event: tk.Event | None = None) -> None:
        self._sync_main_window_size()

    def _on_main_canvas_configure(self, _event: tk.Event) -> None:
        self._sync_main_window_size()

    def _sync_main_window_size(self) -> None:
        width = max(1, self._main_canvas.winfo_width())
        available_h = max(1, self._main_canvas.winfo_height())
        needed_h = max(1, self.main_frame.winfo_reqheight())
        height = max(available_h, needed_h)
        if (width, height) != getattr(self, "_main_item_size", None):
            self._main_item_size = (width, height)
            self._main_canvas.itemconfigure(
                self._main_window_id, width=width, height=height
            )
        self._main_canvas.configure(scrollregion=(0, 0, width, height))
        self._update_main_scrollbar()

    def _update_main_scrollbar(self) -> None:
        needed = self.main_frame.winfo_reqheight()
        available = self._main_canvas.winfo_height()
        if needed > available + 1:
            if not self._main_vsb.winfo_ismapped():
                self._main_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        else:
            if self._main_vsb.winfo_ismapped():
                self._main_vsb.pack_forget()
                self._main_canvas.yview_moveto(0)

    def _bind_main_mousewheel(self) -> None:
        def walk(widget: tk.Misc) -> None:
            widget.bind("<MouseWheel>", self._on_main_mousewheel, add="+")
            widget.bind("<Button-4>", self._on_main_mousewheel, add="+")
            widget.bind("<Button-5>", self._on_main_mousewheel, add="+")
            for child in widget.winfo_children():
                walk(child)

        walk(self.main_frame)

    def _on_main_mousewheel(self, event: tk.Event) -> None:
        if not self._main_vsb.winfo_ismapped():
            return
        try:
            widget_class = event.widget.winfo_class()
        except Exception:
            return
        if widget_class in {"Treeview", "Text", "Listbox"}:
            return
        if getattr(event, "num", None) == 4:
            self._main_canvas.yview_scroll(-1, "units")
            return
        if getattr(event, "num", None) == 5:
            self._main_canvas.yview_scroll(1, "units")
            return
        delta = getattr(event, "delta", 0)
        if not delta:
            return
        step = -1 if delta > 0 else 1
        if abs(delta) >= 120:
            step = int(-delta / 120)
        self._main_canvas.yview_scroll(step, "units")

    @staticmethod
    def _geometry_size(geometry: str) -> tuple[int, int, str]:
        match = re.match(r"^(\d+)x(\d+)([+-]\d+[+-]\d+)?", geometry or "")
        if not match:
            return 0, 0, ""
        return int(match.group(1)), int(match.group(2)), match.group(3) or ""

    def _apply_simple_geometry(self) -> None:
        self.root.minsize(620, 340)
        self.root.update_idletasks()
        required_w = max(620, self.main_frame.winfo_reqwidth())
        required_h = max(340, self.main_frame.winfo_reqheight())
        saved_w, saved_h, suffix = self._geometry_size(self._simple_geometry)
        max_w = max(620, self.root.winfo_screenwidth() - 80)
        max_h = max(340, self.root.winfo_screenheight() - 120)
        width = min(max(required_w, saved_w), max_w)
        height = min(max(required_h, saved_h), max_h)
        self.root.geometry(f"{width}x{height}{suffix}")
        self.root.after_idle(self._sync_main_window_size)

    def _apply_mode_visibility(self, initial: bool = False) -> None:
        adv = self.advanced_mode_var.get()

        if not initial:
            cur_geo = self.root.geometry()
            if adv:
                self._simple_geometry = cur_geo
            else:
                self._advanced_geometry = cur_geo

        if adv:
            self.simple_browse_btn.pack_forget()
            self.simple_names_btn.pack_forget()
            self.src_browse_file_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.src_browse_files_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.src_browse_dir_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.scan_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.deep_scan_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.open_logs_btn.pack(side=tk.LEFT)
            self.simple_info_label.pack_forget()
            self.preset_row.pack(fill=tk.X, before=self.action_row)
            self.desc_row.pack(fill=tk.X, pady=(4, 0), before=self.action_row)
            self.out_row.pack(fill=tk.X, pady=(8, 0), before=self.cloud_row)
            self.adv_enc_frame.pack(fill=tk.X)
            self.adv_paned.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
            self.start_btn.configure(text="Start Conversion")
            self.paths_frame.configure(text="1. Source & Output")
            self.ctrl_frame.configure(text="2. Preset & Conversion")
            self.root.minsize(1040, 720)
            adv_w, adv_h, adv_suffix = self._geometry_size(self._advanced_geometry)
            max_w = max(1040, self.root.winfo_screenwidth() - 80)
            max_h = max(720, self.root.winfo_screenheight() - 120)
            if adv_w and adv_h:
                self.root.geometry(
                    f"{min(adv_w, max_w)}x{min(adv_h, max_h)}{adv_suffix}"
                )
            else:
                self.root.geometry(self._advanced_geometry)
        else:
            self.src_browse_file_btn.pack_forget()
            self.src_browse_files_btn.pack_forget()
            self.src_browse_dir_btn.pack_forget()
            self.simple_browse_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.simple_names_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.scan_btn.pack_forget()
            self.deep_scan_btn.pack_forget()
            self.open_logs_btn.pack_forget()
            self.preset_row.pack_forget()
            self.desc_row.pack_forget()
            self.out_row.pack_forget()
            self.adv_enc_frame.pack_forget()
            self.adv_paned.pack_forget()
            self.simple_info_label.pack(fill=tk.X, pady=(4, 0))
            self.start_btn.configure(text="Convert to MP3 + FLAC")
            self.paths_frame.configure(text="1. Source")
            self.ctrl_frame.configure(text="2. Convert")
            self._apply_simple_geometry()
        self._update_simple_browse()
        self.root.after_idle(self._sync_main_window_size)

    def _on_toggle_advanced_mode(self) -> None:
        self._apply_mode_visibility(initial=False)
        self._persist_settings()

    def _update_simple_browse(self) -> None:
        mode = self.target_mode_var.get()
        if mode == "file":
            self.simple_browse_btn.configure(
                text="Choose Audio File…", command=self._browse_source_file
            )
        elif mode == "files":
            self.simple_browse_btn.configure(
                text="Choose Audio Files…", command=self._browse_source_files
            )
        else:
            self.simple_browse_btn.configure(
                text="Choose Folder…", command=self._browse_source_dir
            )

    def _on_target_mode_changed(self) -> None:
        mode = self.target_mode_var.get()
        labels = {
            "file": "Source (audio):",
            "files": "Source files:",
            "folder": "Source Folder:",
        }
        self.src_label.configure(text=labels.get(mode, "Source (audio):"))
        if mode == "files" and self.selected_wav_files:
            self.source_path_var.set(self._selected_files_summary())
        self._update_simple_browse()
        self._update_start_button_state()
        self._persist_settings()

    def _selected_files_summary(self) -> str:
        count = len(self.selected_wav_files)
        if count == 0:
            return ""
        if count == 1:
            return str(self.selected_wav_files[0])
        return f"{count} source files selected"

    # ------------------------------------------------------------------
    # Sets / Metadata / Transcription UI handlers
    # ------------------------------------------------------------------

    def _refresh_set_selector(self) -> None:
        sets = self.db.list_album_sets()
        self._sets_by_label.clear()
        labels = ["(Template / Custom)"]
        selected_label = "(Template / Custom)"
        for s in sets:
            lbl = f"{s.name} [{s.term}]" if s.term else s.name
            self._sets_by_label[lbl] = s
            labels.append(lbl)
            if s.set_id == self.active_set_id:
                selected_label = lbl
        self.active_set_combo.configure(values=labels)
        self.active_set_label_var.set(selected_label)

    def _on_active_set_changed(self, _event: tk.Event | None = None) -> None:
        lbl = self.active_set_label_var.get()
        chosen = self._sets_by_label.get(lbl)
        if chosen is not None:
            self.active_set_id = chosen.set_id
            self.metadata_template = chosen.to_metadata()
        else:
            self.active_set_id = ""
        self._schedule_persist_settings()

    def _open_metadata_editor(
        self, initial_files: list[Path] | None = None
    ) -> None:
        def _on_saved() -> None:
            self._refresh_set_selector()
            self.refresh_index_table()

        def _on_use_template(meta: AudioMetadata, set_id: str) -> None:
            self.metadata_template = meta
            self.active_set_id = set_id
            self.embed_metadata_var.set(True)
            self._refresh_set_selector()
            self._persist_settings()

        MetadataEditorDialog(
            self.root,
            self.db,
            self.logger,
            initial_files=initial_files,
            initial_set_id=self.active_set_id,
            initial_transcription_opts=self.transcription_opts,
            ffmpeg_exe=find_ffmpeg_executable() or "ffmpeg",
            on_saved=_on_saved,
            on_use_template=_on_use_template,
        )

    def _open_transcription_settings(self) -> None:
        def _on_confirm(opts: TranscriptionOptions) -> None:
            self.transcription_opts = opts
            self.transcribe_enabled_var.set(True)
            self._persist_settings()

        TranscriptionDialog(
            self.root,
            self.transcription_opts,
            run_button_label="Save Settings",
            on_confirm=_on_confirm,
        )

    # ------------------------------------------------------------------
    # Auto Namer Integration
    # ------------------------------------------------------------------

    def _is_namer_source_available(self) -> bool:
        try:
            cfg = NamerConfig.from_settings(self.settings)
            return cfg.source_dir is not None and cfg.source_dir.is_dir()
        except OSError:
            return False

    def _update_namer_settings(self, updated: dict[str, object]) -> None:
        self.settings.update(updated)
        self._namer_source_was_available = self._is_namer_source_available()
        self._persist_settings()

    def _open_namer_inspection(self) -> None:
        if self._namer_dialog is not None and self._namer_dialog.winfo_exists():
            self._namer_dialog.lift()
            self._namer_dialog.focus_set()
            return

        def _on_dialog_close() -> None:
            self._namer_dialog = None

        self._namer_dialog = NamerInspectionDialog(
            self.root,
            get_settings=lambda: self.settings,
            on_save_settings=self._update_namer_settings,
            db=self.db,
            logger=self.logger,
            on_close=_on_dialog_close,
        )

    def _open_namer_settings(self) -> None:
        def _on_saved(updated: dict[str, object]) -> None:
            self._update_namer_settings(updated)
            if self._namer_dialog is not None and self._namer_dialog.winfo_exists():
                self._namer_dialog.rescan()

        NamerSettingsDialog(self.root, self.settings, _on_saved)

    def _open_user_manual(self) -> None:
        ManualDialog(self.root)

    def _open_loudness_checker(self) -> None:
        paths = self._audio_checker_paths()
        try:
            target = float(self.settings.get("loudness_target_lufs", -16.0))
        except (TypeError, ValueError):
            target = -16.0
        try:
            tolerance = float(self.settings.get("loudness_tolerance_lu", 3.0))
        except (TypeError, ValueError):
            tolerance = 3.0
        LoudnessDialog(
            self.root,
            paths,
            find_ffmpeg_executable() or "ffmpeg",
            target_lufs=target,
            tolerance_lu=tolerance,
            logger=self.logger,
        )

    def _audio_checker_paths(self) -> list[Path]:
        selected = [
            Path(str(self._row_cache[iid].get("wav_path")))
            for iid in self.tree.selection()
            if iid in self._row_cache and self._row_cache[iid].get("wav_path")
        ]
        if selected:
            return selected
        mode = self.target_mode_var.get()
        if mode == "files":
            return list(self.selected_wav_files)
        raw = self.source_path_var.get().strip()
        if not raw:
            return []
        path = Path(raw)
        try:
            if path.is_file():
                return [path]
            if path.is_dir():
                return find_source_files(path, self.logger)
        except OSError:
            return []
        return []

    def _open_manual_html(self) -> None:
        open_manual_in_browser()

    def _save_manual_markdown(self) -> None:
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save User Manual as Markdown",
            defaultextension=".md",
            initialfile="ChapelSound_User_Manual.md",
            filetypes=[("Markdown", "*.md"), ("All files", "*.*")],
        )
        if not target:
            return
        try:
            write_manual_markdown(Path(target))
        except OSError as exc:
            messagebox.showerror(
                "User Manual", f"Could not save the manual:\n{exc}", parent=self.root
            )
            return
        messagebox.showinfo(
            "User Manual", f"Manual saved to:\n{target}", parent=self.root
        )

    def _show_shortcuts(self) -> None:
        messagebox.showinfo(
            "Keyboard Shortcuts",
            "Ctrl+Enter   Start conversion\n"
            "Esc          Cancel / close\n"
            "F1           Open the user manual\n"
            "F5           Rescan source folder\n"
            "Ctrl+F       Focus search\n"
            "Ctrl+A       Select all index rows\n"
            "Delete       Remove selected index rows\n"
            "Ctrl+O       Choose source files\n"
            "Ctrl+Shift+O Choose source folder\n"
            "Ctrl+L       Audio Content Checker\n"
            "Ctrl+,       Auto Namer settings",
            parent=self.root,
        )

    def _expire_namer_testimonies_now(self, silent: bool = False) -> None:
        cfg = NamerConfig.from_settings(self.settings)
        if cfg.testimony_dir is None or cfg.testimony_archive_dir is None:
            if not silent:
                messagebox.showinfo(
                    "Testimony Folders Not Configured",
                    "Configure both Public Testimony Folder and Testimony Archive Folder "
                    "in Auto Namer Settings… first.",
                    parent=self.root,
                )
            return
        if not silent:
            preview = expire_public_testimonies(
                cfg.testimony_dir,
                cfg.testimony_archive_dir,
                cfg.testimony_public_days,
                logger=self.logger,
                dry_run=True,
                db=self.db,
            )
            if preview.preview_files:
                listed = "\n".join(p.name for p in preview.preview_files[:20])
                if len(preview.preview_files) > 20:
                    listed += f"\n… and {len(preview.preview_files) - 20} more"
                if not messagebox.askyesno(
                    "Expire Public Testimonies?",
                    f"{len(preview.preview_files)} public file(s) are old enough and "
                    f"have an archive copy:\n\n{listed}\n\nDelete them?",
                    parent=self.root,
                ):
                    return
        res = expire_public_testimonies(
            cfg.testimony_dir,
            cfg.testimony_archive_dir,
            cfg.testimony_public_days,
            logger=self.logger,
            db=self.db,
        )
        if not silent:
            messagebox.showinfo(
                "Public Testimony Expiry",
                f"Expired deleted: {len(res.deleted_files)}\n"
                f"Skipped (no archive copy): {len(res.skipped_no_archive)}\n"
                f"Errors: {len(res.errors)}",
                parent=self.root,
            )

    def _run_startup_namer_tasks(self) -> None:
        self._namer_startup_after_id = None
        self._expire_namer_testimonies_now(silent=True)
        self._namer_source_was_available = self._is_namer_source_available()
        self._namer_drive_after_id = self.root.after(3000, self._poll_namer_drive)

    def _poll_namer_drive(self) -> None:
        available = self._is_namer_source_available()
        if (
            available
            and not self._namer_source_was_available
            and bool(self.settings.get("namer_autoopen_on_drive_insert", False))
        ):
            self.logger.info(
                "Auto Namer source directory appeared (%s); opening Inspection Pane.",
                self.settings.get("namer_source_dir", ""),
            )
            self._open_namer_inspection()
        self._namer_source_was_available = available
        self._namer_drive_after_id = self.root.after(3000, self._poll_namer_drive)

    # ------------------------------------------------------------------
    # Presets, Formats & Naming
    # ------------------------------------------------------------------

    def _on_preset_selected(self, _event: tk.Event | None = None) -> None:
        label = self.preset_label_var.get()
        preset_id = PRESET_ID_BY_LABEL.get(label, "custom")
        preset = PRESET_BY_ID[preset_id]
        self.preset_desc_var.set(preset.description)

        if preset_id != "custom":
            self._updating_preset_fields = True
            try:
                self.quality_var.set(preset.quality)
                self.channels_label_var.set(
                    CHANNEL_TO_LABEL.get(preset.channels, "Mono (-ac 1)")
                )
                self.sample_rate_label_var.set(
                    SAMPLE_RATE_TO_LABEL.get(preset.sample_rate, "Source")
                )
                self.audio_filter_var.set(preset.audio_filter)
            finally:
                self._updating_preset_fields = False

        fmt = self._current_format()
        if self.quality_var.get() not in fmt.quality_choices:
            self.quality_var.set(fmt.default_quality)

        self._update_ffmpeg_preview()
        self._persist_settings()

    def _on_manual_encoding_change(self, _event: tk.Event | None = None) -> None:
        if self._updating_preset_fields:
            return
        q = self.quality_var.get()
        ch = CHANNEL_CHOICES.get(self.channels_label_var.get(), 1)
        sr = SAMPLE_RATE_CHOICES.get(self.sample_rate_label_var.get(), "source")
        af = self.audio_filter_var.get().strip()

        matched_id = "custom"
        for p in FFMPEG_PRESETS:
            if p.preset_id == "custom":
                continue
            if (
                p.quality == q
                and p.channels == ch
                and p.sample_rate == sr
                and p.audio_filter.strip() == af
            ):
                matched_id = p.preset_id
                break

        matched_preset = PRESET_BY_ID[matched_id]
        self.preset_label_var.set(matched_preset.label)
        self.preset_desc_var.set(matched_preset.description)
        self._update_ffmpeg_preview()
        self._schedule_persist_settings()

    def _naming_int(
        self, var: tk.StringVar, fallback: int, low: int, high: int
    ) -> int:
        try:
            value = int(var.get())
        except (tk.TclError, ValueError):
            return fallback
        return max(low, min(high, value))

    def _current_format(self) -> OutputFormat:
        if not self.advanced_mode_var.get():
            return get_output_format("mp3")
        return OUTPUT_FORMAT_BY_LABEL.get(
            self.output_format_var.get(), get_output_format(DEFAULT_OUTPUT_FORMAT)
        )

    def _on_format_selected(self, _event: tk.Event | None = None) -> None:
        fmt = self._current_format()
        self.format_description_var.set(fmt.description)
        self.quality_label.configure(text=f"{fmt.quality_label}:")
        self.quality_combo.configure(values=list(fmt.quality_choices))
        self.quality_var.set(fmt.default_quality)
        self._update_ffmpeg_preview()
        self._update_naming_preview()
        self._persist_settings()

    def _naming_sample_wav(self) -> Path | None:
        mode = self.target_mode_var.get()
        if mode == "files":
            return self.selected_wav_files[0] if self.selected_wav_files else None
        if mode == "file":
            raw = self.source_path_var.get().strip()
            path = normalize_path(raw)
            if path is not None and path.suffix.lower() == ".wav":
                return path
            return None
        return None

    def _naming_inputs(self) -> tuple[int, int, int]:
        return (
            self._naming_int(self.naming_start_var, 1, 0, 999999),
            self._naming_int(self.naming_step_var, 1, 1, 10000),
            self._naming_int(self.naming_digits_var, 1, 1, 8),
        )

    def _on_naming_changed(self, _event: tk.Event | None = None) -> None:
        self._update_naming_preview()
        self._schedule_persist_settings()

    def _update_naming_preview(self) -> None:
        from chapelsound.fs_utils import format_output_stem

        fmt = self._current_format()
        custom = self.naming_mode_var.get() == "custom"
        sample = self._naming_sample_wav()

        if sample is None:
            example = Path("example.wav")
            if custom:
                stem = format_output_stem(
                    example,
                    self.naming_pattern_var.get(),
                    0,
                    *self._naming_inputs(),
                )
                self.naming_preview_var.set(f"{stem}{fmt.extension}  (example)")
            else:
                self.naming_preview_var.set(f"example{fmt.extension}  (example)")
            self.naming_note_var.set("")
            return

        if custom:
            stem = format_output_stem(
                sample,
                self.naming_pattern_var.get(),
                0,
                *self._naming_inputs(),
            )
            self.naming_preview_var.set(f"{stem}{fmt.extension}")
        else:
            self.naming_preview_var.set(f"{sample.stem}{fmt.extension}")

        files = (
            self.selected_wav_files
            if self.target_mode_var.get() == "files"
            else [sample]
        )
        if custom and len(files) > 1:
            start, step, digits = self._naming_inputs()
            names = [
                format_output_stem(
                    p, self.naming_pattern_var.get(), i, start, step, digits
                ).lower()
                for i, p in enumerate(files[:200])
            ]
            duplicates = len(names) - len(set(names))
            if duplicates:
                self.naming_note_var.set(
                    f"{duplicates} duplicate name(s) will get (2), (3), … appended."
                )
            else:
                self.naming_note_var.set("")
        else:
            self.naming_note_var.set("")

    def _open_naming_dialog(self) -> None:
        NamingDialog(
            self.root,
            self.naming_mode_var,
            self.naming_pattern_var,
            self.naming_start_var,
            self.naming_step_var,
            self.naming_digits_var,
            self.naming_preview_var,
            self.naming_note_var,
            self._on_naming_changed,
            self._persist_settings,
        )

    def _update_ffmpeg_preview(self) -> None:
        fmt = self._current_format()
        parts = [f"-codec:a {fmt.encoder}"]
        if fmt.format_id in ("mp3", "ogg"):
            parts.append(f"-q:a {self.quality_var.get()}")
        elif fmt.format_id in ("opus", "m4a"):
            parts.append(f"-b:a {self.quality_var.get()}k")
        elif fmt.format_id == "flac":
            parts.append(f"-compression_level {self.quality_var.get()}")
        ch = CHANNEL_CHOICES.get(self.channels_label_var.get(), 1)
        if ch in (1, 2):
            parts.append(f"-ac {ch}")
        sr = SAMPLE_RATE_CHOICES.get(self.sample_rate_label_var.get(), "source")
        if sr != "source":
            parts.append(f"-ar {sr}")
        af = self.audio_filter_var.get().strip()
        filters: list[str] = []
        if self.left_channel_only_var.get():
            filters.append("pan=mono|c0=c0")
        if af:
            filters.append(af)
        if filters:
            parts.append(f'-af "{",".join(filters)}"')
        self.ffmpeg_preview_var.set(" ".join(parts))

    def _show_ffmpeg_help(self) -> None:
        FFmpegHelpDialog(self.root, self._apply_help_preset)

    def _apply_help_preset(self, preset_id: str) -> None:
        preset = PRESET_BY_ID.get(preset_id)
        if preset is None:
            return
        self.preset_label_var.set(preset.label)
        self.preset_desc_var.set(preset.description)
        self.quality_var.set(preset.quality)
        self.channels_label_var.set(
            CHANNEL_TO_LABEL.get(preset.channels, "Mono (-ac 1)")
        )
        self.sample_rate_label_var.set(
            SAMPLE_RATE_TO_LABEL.get(preset.sample_rate, "Source")
        )
        self.audio_filter_var.set(preset.audio_filter)
        self._update_ffmpeg_preview()
        self._persist_settings()

    # ------------------------------------------------------------------
    # Background Index Monitor
    # ------------------------------------------------------------------

    def _background_interval_seconds(self) -> int:
        try:
            interval = int(self.background_index_interval_var.get())
        except (tk.TclError, ValueError):
            interval = 30
        return max(5, min(3600, interval))

    def _schedule_background_tick(self, delay_ms: int | None = None) -> None:
        if self._background_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._background_after_id)
        if delay_ms is None:
            busy = (
                self._background_thread is not None
                and self._background_thread.is_alive()
            )
            delay_ms = 500 if busy else self._background_interval_seconds() * 1000
        self._background_after_id = self.root.after(delay_ms, self._background_tick)

    def _kick_background_monitor(self, force: bool = False) -> None:
        if force or self.background_index_var.get():
            self._schedule_background_tick(100)

    def _on_background_index_toggle(self) -> None:
        self._schedule_persist_settings()
        if self.background_index_var.get():
            self._kick_background_monitor()
        else:
            self._background_cancel_event.set()

    def _on_background_interval_change(self) -> None:
        self._schedule_persist_settings()
        self._kick_background_monitor()

    def _check_source_now(self) -> None:
        self._background_force_check = True
        self._background_next_scan_at = 0.0
        self._kick_background_monitor(force=True)

    def _background_tick(self) -> None:
        self._background_after_id = None
        force = self._background_force_check
        try:
            self._drain_background_results()
            if not self.background_index_var.get() and not force:
                return
            if time.monotonic() < self._background_next_scan_at:
                return
            if self.is_busy or (
                self.worker_thread is not None and self.worker_thread.is_alive()
            ):
                return
            if (
                self._background_thread is not None
                and self._background_thread.is_alive()
            ):
                return

            raw_source = self.source_path_var.get().strip()
            source_path = normalize_path(raw_source) if raw_source else None
            if source_path is None or not (
                source_path.is_dir() or source_path.is_file()
            ):
                return

            raw_output = self.output_dir_var.get().strip()
            output_path = normalize_path(raw_output) if raw_output else None
            options = self._build_options(source_path, output_path)

            self._background_cancel_event.clear()
            self._background_force_check = False
            self._background_next_scan_at = (
                time.monotonic() + self._background_interval_seconds()
            )
            self._background_thread = threading.Thread(
                target=self._run_background_cycle,
                args=(options, source_path),
                daemon=True,
            )
            self._background_thread.start()
        except Exception:
            self.logger.exception("Background index monitor tick failed")
        finally:
            self._schedule_background_tick()

    def _run_background_cycle(
        self, options: ConversionOptions, source_path: Path
    ) -> None:
        try:
            changes = detect_source_index_changes(
                source_path,
                self.db,
                self.logger,
                self._background_cancel_event,
            )
            if self._background_cancel_event.is_set():
                self._background_queue.put(("background_cycle_cancelled",))
                return
            if not changes:
                self._background_queue.put(("background_cycle_clean",))
                return

            self._background_queue.put(("background_changes", len(changes)))
            summary = scan_wav_files_into_index(
                options,
                self.db,
                self.logger,
                None,
                self._background_cancel_event,
                False,
                None,
            )
            self._background_queue.put(
                ("background_scan_done", summary, self._background_cancel_event.is_set())
            )
        except Exception:
            self.logger.exception("Background index cycle failed")
            self._background_queue.put(("background_cycle_error",))

    def _drain_background_results(self) -> None:
        while True:
            try:
                msg = self._background_queue.get_nowait()
            except queue.Empty:
                return
            try:
                kind = msg[0]
                if kind == "background_changes":
                    self.logger.info(
                        "Background index: %d source change(s) detected; scanning.",
                        int(msg[1]),
                    )
                    continue
                if kind in (
                    "background_cycle_clean",
                    "background_cycle_cancelled",
                    "background_cycle_error",
                    "background_scan_done",
                ):
                    self._background_thread = None
                    self._background_next_scan_at = (
                        time.monotonic() + self._background_interval_seconds()
                    )
                if kind == "background_cycle_clean":
                    continue
                if kind == "background_cycle_cancelled":
                    self.logger.info("Background index check cancelled.")
                    continue
                if kind == "background_cycle_error":
                    continue
                if kind != "background_scan_done":
                    continue
                summary = msg[1]
                cancelled = bool(msg[2])
                if cancelled:
                    self.logger.info("Background index scan cancelled.")
                    continue
                self.logger.info(
                    "Background index updated: %d indexed, %d altered, %d renamed, "
                    "%d missing.",
                    summary.get("indexed", 0),
                    summary.get("altered", 0),
                    summary.get("renamed", 0),
                    summary.get("missing", 0),
                )
                if int(summary.get("db_errors", 0)):
                    self.logger.error(
                        "Background index reported %d SQLite write failure(s); "
                        "the next check will retry.",
                        int(summary["db_errors"]),
                    )
                self.refresh_index_table()
            except Exception:
                self.logger.exception(
                    "Failed to handle background index result: %r", msg
                )

    def _cancel_background_scan(self) -> None:
        self._background_cancel_event.set()

    # ------------------------------------------------------------------
    # Busy / Progress / Persistence
    # ------------------------------------------------------------------

    def _set_busy(self, busy: bool, status_text: str | None = None) -> None:
        if busy:
            self._cancel_background_scan()
        if busy and self._progress_reset_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._progress_reset_after_id)
            self._progress_reset_after_id = None
        self.is_busy = busy
        if not busy:
            self._kick_background_monitor()
        normal_or_disabled = tk.DISABLED if busy else tk.NORMAL
        readonly_or_disabled = tk.DISABLED if busy else "readonly"

        for widget in (
            self.mode_file_rb,
            self.mode_files_rb,
            self.mode_folder_rb,
            self.src_entry,
            self.out_entry,
            self.src_browse_file_btn,
            self.src_browse_files_btn,
            self.src_browse_dir_btn,
            self.simple_browse_btn,
            self.simple_names_btn,
            self.out_browse_btn,
            self.out_clear_btn,
            self.scan_btn,
            self.deep_scan_btn,
            self.clear_db_btn,
            self.clean_missing_btn,
            self.force_chk,
            self.cloud_chk,
            self.left_only_chk,
            self.af_entry,
            self.naming_pattern_entry,
            self.show_popup_chk,
            self.embed_meta_chk,
            self.auto_track_chk,
            self.edit_tags_btn,
            self.transcribe_chk,
            self.transcribe_cfg_btn,
        ):
            widget.configure(state=normal_or_disabled)

        for combo in (
            self.preset_combo,
            self.quality_combo,
            self.channels_combo,
            self.sample_rate_combo,
            self.workers_spin,
            self.format_combo,
            self.active_set_combo,
        ):
            combo.configure(state=readonly_or_disabled)

        for spin in (
            self.naming_start_spin,
            self.naming_step_spin,
            self.naming_digits_spin,
        ):
            spin.configure(state=normal_or_disabled)

        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        self._update_start_button_state()
        if status_text is not None:
            self.current_file_var.set(status_text)

    def _update_start_button_state(self) -> None:
        if self.target_mode_var.get() == "files":
            has_input = any(p.is_file() for p in self.selected_wav_files)
        else:
            has_input = bool(self.source_path_var.get().strip())
        state = tk.NORMAL if has_input and not self.is_busy else tk.DISABLED
        self.start_btn.configure(state=state)

    def _on_escape(self, _event: tk.Event | None = None) -> None:
        if self.is_busy:
            self.cancel_job()

    def _handle_ui_exception(
        self, exc_type: type[BaseException], exc_value: BaseException, exc_tb
    ) -> None:
        self.logger.error(
            "Unhandled UI error", exc_info=(exc_type, exc_value, exc_tb)
        )
        messagebox.showerror(
            "Unexpected Error",
            f"{exc_type.__name__}: {exc_value}\n\nSee the log for details.",
        )

    def _open_last_output(self) -> None:
        if self._last_output_dir is None:
            return
        if self._last_output_dir.exists():
            self._open_folder(self._last_output_dir)
        else:
            messagebox.showinfo(
                "Folder Not Found",
                f"The output folder no longer exists:\n{self._last_output_dir}",
            )

    def _update_progress_display(self, fraction: float) -> None:
        fraction = max(0.0, min(1.0, fraction))
        self.progress_bar.configure(value=fraction * 100)
        self.progress_percent_var.set(f"{int(round(fraction * 100))}%")
        self.progress_eta_var.set(self._format_eta(fraction))

    def _format_eta(self, fraction: float) -> str:
        if self._job_started_at is None or fraction <= 0.01 or fraction >= 0.999:
            return ""
        elapsed = time.monotonic() - self._job_started_at
        remaining = elapsed * (1.0 - fraction) / fraction
        if remaining < 1:
            return ""
        total_seconds = int(round(remaining))
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"~{hours}h {minutes:02d}m left"
        if minutes:
            return f"~{minutes}m {seconds:02d}s left"
        return f"~{seconds}s left"

    def _schedule_progress_reset(self) -> None:
        if self._progress_reset_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._progress_reset_after_id)
        self._progress_reset_after_id = self.root.after(
            2000, self._reset_progress_after_job
        )

    def _reset_progress_after_job(self) -> None:
        self._progress_reset_after_id = None
        if self.is_busy:
            return
        self.progress_bar.configure(value=0)
        self.progress_percent_var.set(
            "Stopped" if self.cancel_event.is_set() else "Done"
        )
        self.progress_eta_var.set("")

    def _notify_conversion_finished(self, stats: dict[str, int]) -> None:
        if self.cancel_event.is_set() or not self.show_completion_popup_var.get():
            return
        self.root.update_idletasks()
        if stats["found"] == 0:
            title = "Nothing to convert"
            message = "No audio files were found in the selected location."
            out_dir = None
        else:
            title = (
                "Conversion finished with errors"
                if stats["failed"]
                else "Conversion successful"
            )
            parts = [f"{stats['converted']} converted"]
            if stats["skipped"]:
                parts.append(f"{stats['skipped']} skipped")
            if stats.get("cloud_skipped"):
                parts.append(f"{stats['cloud_skipped']} cloud-only skipped")
            if stats["failed"]:
                parts.append(f"{stats['failed']} failed")
            message = ", ".join(parts) + "."
            out_dir = self._last_output_dir

        CompletionDialog(
            self.root, title, message, out_dir, self._open_last_output
        )

    def _current_settings_dict(self) -> dict[str, object]:
        try:
            workers = max(1, min(16, int(self.workers_var.get())))
        except (tk.TclError, ValueError):
            workers = DEFAULT_WORKERS

        preset_id = PRESET_ID_BY_LABEL.get(self.preset_label_var.get(), "custom")
        cur_geo = self.root.geometry()
        if self.advanced_mode_var.get():
            self._advanced_geometry = cur_geo
        else:
            self._simple_geometry = cur_geo

        return {
            "advanced_mode": bool(self.advanced_mode_var.get()),
            "target_mode": self.target_mode_var.get(),
            "background_index_enabled": bool(self.background_index_var.get()),
            "background_index_interval_seconds": self._background_interval_seconds(),
            "source_path": self.source_path_var.get().strip(),
            "output_dir": self.output_dir_var.get().strip(),
            "preset_id": preset_id,
            "quality": self.quality_var.get(),
            "channels": CHANNEL_CHOICES.get(self.channels_label_var.get(), 1),
            "sample_rate": SAMPLE_RATE_CHOICES.get(
                self.sample_rate_label_var.get(), "source"
            ),
            "audio_filter": self.audio_filter_var.get().strip(),
            "force": bool(self.force_reconvert_var.get()),
            "allow_cloud_download": bool(self.allow_cloud_var.get()),
            "left_channel_only": bool(self.left_channel_only_var.get()),
            "workers": workers,
            "output_format": self._current_format().format_id,
            "keep_flac_archive": bool(self.keep_flac_var.get()),
            "flac_compression": str(self.flac_compression_var.get() or "5"),
            "archive_apply_filters": bool(self.archive_filters_var.get()),
            "delete_wav_after_verify": bool(self.delete_wav_var.get()),
            "naming_mode": self.naming_mode_var.get(),
            "naming_pattern": self.naming_pattern_var.get(),
            "naming_start": self._naming_int(self.naming_start_var, 1, 0, 999999),
            "naming_step": self._naming_int(self.naming_step_var, 1, 1, 10000),
            "naming_digits": self._naming_int(self.naming_digits_var, 1, 1, 8),
            "show_completion_popup": bool(self.show_completion_popup_var.get()),
            "selected_files": [str(p) for p in self.selected_wav_files],
            "sort_col": self._sort_col,
            "sort_reverse": self._sort_reverse,
            "current_folder_only": bool(self.current_folder_only_var.get()),
            "simple_geometry": self._simple_geometry,
            "advanced_geometry": self._advanced_geometry,
            "embed_metadata": bool(self.embed_metadata_var.get()),
            "active_set_id": self.active_set_id,
            "metadata_template": self.metadata_template.to_dict(),
            "metadata_auto_track": bool(self.metadata_auto_track_var.get()),
            "metadata_autofill": bool(
                self.settings.get("metadata_autofill", True)
            ),
            "metadata_track_start": self.metadata_track_start,
            "metadata_title_from_filename": self.metadata_title_from_filename,
            "loudness_target_lufs": float(
                self.settings.get("loudness_target_lufs", -16.0)
            ),
            "loudness_tolerance_lu": float(
                self.settings.get("loudness_tolerance_lu", 3.0)
            ),
            "transcription_enabled": bool(self.transcribe_enabled_var.get()),
            "transcription_backend": self.transcription_opts.backend,
            "transcription_model": self.transcription_opts.model_name,
            "transcription_model_path": self.transcription_opts.model_path,
            "transcription_whisper_cli": self.transcription_opts.whisper_cli_exe,
            "transcription_language": self.transcription_opts.language,
            "transcription_embed_in_mp3": self.transcription_opts.embed_in_mp3,
            "transcription_export_srt": self.transcription_opts.export_srt,
            "transcription_export_txt": self.transcription_opts.export_txt,
            "transcription_api_base_url": self.transcription_opts.api_base_url,
            "transcription_api_model": self.transcription_opts.api_model,
            "namer_source_dir": self.settings.get("namer_source_dir", ""),
            "namer_recordings_dir": self.settings.get("namer_recordings_dir", ""),
            "namer_testimony_dir": self.settings.get("namer_testimony_dir", ""),
            "namer_testimony_archive_dir": self.settings.get(
                "namer_testimony_archive_dir", ""
            ),
            "namer_testimony_table": self.settings.get("namer_testimony_table", ""),
            "namer_series_table": self.settings.get("namer_series_table", ""),
            "namer_filename_regex": self.settings.get("namer_filename_regex", ""),
            "namer_testimony_max_seconds": self.settings.get(
                "namer_testimony_max_seconds", 900
            ),
            "namer_testimony_public_days": self.settings.get(
                "namer_testimony_public_days", 30
            ),
            "namer_min_keep_seconds": self.settings.get(
                "namer_min_keep_seconds", DEFAULT_NAMER_MIN_KEEP_SECONDS
            ),
            "namer_close_on_source_disconnect": bool(
                self.settings.get("namer_close_on_source_disconnect", True)
            ),
            "namer_hour_slots": self.settings.get("namer_hour_slots", []),
            "namer_hour_tolerance_min": self.settings.get(
                "namer_hour_tolerance_min", 20
            ),
            "namer_autoopen_on_drive_insert": bool(
                self.settings.get("namer_autoopen_on_drive_insert", False)
            ),
            "namer_archive_after_copy": bool(
                self.settings.get("namer_archive_after_copy", True)
            ),
        }

    def _persist_settings(self) -> None:
        if self._settings_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._settings_after_id)
            self._settings_after_id = None
        save_settings(
            self.paths.settings_file, self._current_settings_dict(), self.logger
        )

    def _schedule_persist_settings(self) -> None:
        if self._settings_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._settings_after_id)
        self._settings_after_id = self.root.after(400, self._persist_settings)

    def _on_current_folder_filter_changed(self) -> None:
        self.refresh_index_table()
        self._schedule_persist_settings()

    # ------------------------------------------------------------------
    # Browsing & File Manager Helpers
    # ------------------------------------------------------------------

    def _default_browse_dir(self) -> str:
        raw = self.source_path_var.get().strip()
        if raw:
            p = normalize_path(raw)
            if p is not None:
                if p.is_dir():
                    return str(p)
                if p.parent.is_dir():
                    return str(p.parent)
        desktop = Path.home() / "Desktop"
        return str(desktop if desktop.is_dir() else Path.home())

    def _browse_source_file(self) -> None:
        chosen = filedialog.askopenfilename(
            initialdir=self._default_browse_dir(),
            title="Select Source Audio File",
            filetypes=[
                ("Audio Files", "*.wav *.WAV *.flac *.FLAC"),
                ("All Files", "*.*"),
            ],
        )
        if chosen:
            norm = str(normalize_path(chosen) or chosen)
            self.target_mode_var.set("file")
            self.source_path_var.set(norm)
            self._on_target_mode_changed()
            self.logger.info("Selected source file: %s", norm)

    def _browse_source_files(self) -> None:
        initial = self._default_browse_dir()
        chosen = filedialog.askopenfilenames(
            initialdir=initial,
            title="Select Source Audio Files",
            filetypes=[
                ("Audio Files", "*.wav *.WAV *.flac *.FLAC"),
                ("All Files", "*.*"),
            ],
        )
        if not chosen:
            return
        self.selected_wav_files = [
            Path(normalize_path(p) or p)
            for p in chosen
            if p.lower().endswith(SOURCE_AUDIO_SUFFIXES)
        ]
        self.target_mode_var.set("files")
        self.source_path_var.set(self._selected_files_summary())
        self._on_target_mode_changed()
        self.logger.info("Selected %d source file(s).", len(self.selected_wav_files))

    def _browse_source_dir(self) -> None:
        chosen = filedialog.askdirectory(
            initialdir=self._default_browse_dir(), title="Select Source Audio Folder"
        )
        if chosen:
            norm = str(normalize_path(chosen) or chosen)
            self.target_mode_var.set("folder")
            self.source_path_var.set(norm)
            self._on_target_mode_changed()
            self.logger.info("Selected source folder: %s", norm)

    def _browse_output_dir(self) -> None:
        init_dir = self.output_dir_var.get().strip() or self._default_browse_dir()
        chosen = filedialog.askdirectory(
            initialdir=init_dir, title="Select Output MP3 Folder"
        )
        if chosen:
            norm = str(normalize_path(chosen) or chosen)
            self.output_dir_var.set(norm)
            self._persist_settings()
            self.logger.info("Selected output folder: %s", norm)

    def _clear_output_dir(self) -> None:
        self.output_dir_var.set("")
        self._persist_settings()
        self.logger.info(
            "Output directory cleared; MP3s and FLACs will be written next to the sources."
        )

    def _open_folder(self, folder_path: Path) -> None:
        try:
            open_folder_in_file_manager(folder_path)
        except Exception as exc:
            self.logger.warning("Could not open folder %s: %s", folder_path, exc)
            messagebox.showinfo("Folder Path", f"Path:\n{folder_path}")

    def _reveal_file(self, file_path: Path) -> None:
        try:
            reveal_file_in_file_manager(file_path)
        except Exception as exc:
            self.logger.warning("Could not reveal %s: %s", file_path, exc)
            messagebox.showinfo("File Path", f"Path:\n{file_path}")

    def _open_logs_dir(self) -> None:
        log_dir = self.paths.log_file.parent
        log_dir.mkdir(parents=True, exist_ok=True)
        self._open_folder(log_dir)

    def _copy_log_view(self) -> None:
        content = self.log_text.get("1.0", tk.END).strip()
        self.root.clipboard_clear()
        self.root.clipboard_append(content)

    def _clear_log_view(self) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)

    # ------------------------------------------------------------------
    # Index Table Filtering, Sorting & Rendering
    # ------------------------------------------------------------------

    def _on_search_key_release(self, _event: tk.Event) -> None:
        if self._search_after_id is not None:
            self.root.after_cancel(self._search_after_id)
        self._search_after_id = self.root.after(150, self.refresh_index_table)

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.status_filter_var.set("ALL")
        self.state_filter_var.set("ALL")
        self.current_folder_only_var.set(False)
        self.refresh_index_table()

    def _clean_missing_and_moved(self) -> None:
        if self.is_busy:
            return
        removed = self.db.delete_missing_and_moved()
        self.logger.info("Removed %d missing/moved record(s) from index.", removed)
        self.refresh_index_table()

    def _reset_index(self) -> None:
        if self.is_busy:
            return
        if messagebox.askyesno(
            "Reset Index",
            "Clear all records from the SQLite index? (Existing .mp3 files will not be deleted.)",
        ):
            self.db.clear_all()
            self.refresh_index_table()

    def _determine_row_tag(self, r: dict[str, object]) -> str:
        status = str(r.get("status") or "").lower()
        state = str(r.get("file_state") or "").lower()
        avail = str(r.get("availability") or "local").lower()

        if status == "missing" or state == "missing":
            return "missing"
        if status == "moved" or state == "renamed_away":
            return "moved"
        if status == "failed":
            return "failed"
        if state in ALTERED_TAG_STATES:
            return "altered"
        if state in RENAMED_FILE_STATES:
            return "renamed"
        if avail == "cloud_only" or state == "cloud_only":
            return "cloud_only"
        if status in ("converted", "skipped", "pending"):
            return status
        return "pending"

    def _row_to_tree_values(self, r: dict[str, object]) -> tuple:
        notes = str(r.get("notes") or "")
        err = str(r.get("last_error") or "")
        display_note = notes or (err.splitlines()[0] if err else "")
        edit_note = self._edit_notes_by_path.get(str(r.get("wav_path") or ""))
        if edit_note is not None:
            edit_flag = "✎ Needs editing"
            if edit_note.strip():
                edit_flag += f": {edit_note.strip()}"
            display_note = f"{display_note} | {edit_flag}" if display_note else edit_flag
        avail = str(r.get("availability") or "local")
        checksum_disp = format_checksum_short(str(r.get("wav_checksum") or ""), avail)
        preset_disp = str(r.get("preset_name") or r.get("encode_profile") or "-")
        meta_disp = str(r.get("meta_summary") or "-")
        return (
            r["rel_key"],
            str(r["status"]).upper(),
            format_file_state_label(str(r.get("file_state") or "ok")),
            checksum_disp,
            format_bytes(r.get("wav_size")),
            format_bytes(r.get("mp3_size")),
            preset_disp,
            meta_disp,
            format_timestamp_display(str(r.get("updated_at") or "")),
            display_note,
        )

    def _active_source_root(self) -> Path | None:
        # Bug Fix #2: handle "files" mode via common_source_root
        mode = self.target_mode_var.get()
        raw = self.source_path_var.get().strip()
        selected_key = tuple(str(p) for p in self.selected_wav_files)
        cache_key = (mode, raw, selected_key)
        if cache_key == self._src_root_cache_key:
            return self._src_root_cache

        if mode == "files":
            existing = [p for p in self.selected_wav_files if p.is_file()]
            path = common_source_root(existing)
        else:
            path = normalize_path(raw) if raw else None
            if path is not None and path.is_file():
                path = path.parent

        self._src_root_cache_key = cache_key
        self._src_root_cache = path
        return path

    def _row_matches_active_filter(self, r: dict[str, object]) -> bool:
        status_filter = self.status_filter_var.get()
        if status_filter and status_filter != "ALL":
            if str(r.get("status") or "").upper() != status_filter:
                return False

        state_filter = self.state_filter_var.get()
        if state_filter and state_filter != "ALL":
            fs = str(r.get("file_state") or "").lower()
            av = str(r.get("availability") or "").lower()
            st = str(r.get("status") or "").lower()
            if state_filter == "CLOUD-ONLY":
                if av != "cloud_only" and fs != "cloud_only":
                    return False
            elif state_filter == "MISSING / MOVED":
                if st not in ("missing", "moved") and fs not in STATE_FILTER_GROUPS[
                    state_filter
                ]:
                    return False
            elif fs not in STATE_FILTER_GROUPS.get(state_filter, frozenset()):
                return False

        if self.current_folder_only_var.get():
            source_root = self._active_source_root()
            if source_root is not None:
                try:
                    if not Path(str(r.get("wav_path") or "")).is_relative_to(
                        source_root
                    ):
                        return False
                except (ValueError, OSError):
                    return False

        search = self.search_var.get().strip().lower()
        if search:
            haystacks = (
                str(r.get("rel_key") or "").lower(),
                str(r.get("wav_path") or "").lower(),
                str(r.get("wav_checksum") or "").lower(),
                str(r.get("meta_summary") or "").lower(),
                str(r.get("notes") or "").lower(),
                str(r.get("previous_wav_path") or "").lower(),
                str(r.get("last_error") or "").lower(),
            )
            if not any(search in h for h in haystacks):
                return False
        return True

    def _sort_key_for_row(self, r: dict[str, object], col: str) -> object:
        if col == "rel_key":
            return natural_sort_key(str(r.get("rel_key") or ""))
        if col == "wav_size":
            return int(r.get("wav_size") or 0)
        if col == "mp3_size":
            val = r.get("mp3_size")
            return int(val) if val is not None else -1
        if col == "file_state":
            return format_file_state_label(str(r.get("file_state") or "")).lower()
        if col == "notes":
            return str(r.get("notes") or r.get("last_error") or "").lower()
        return str(r.get(col) or "").lower()

    def _update_heading_indicators(self) -> None:
        for col, text, _w, _anc in self.COLUMN_DEFS:
            if col == self._sort_col:
                arrow = " ▼" if self._sort_reverse else " ▲"
                self.tree.heading(col, text=f"{text}{arrow}")
            else:
                self.tree.heading(col, text=text)

    def _sort_by_column(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col
            self._sort_reverse = False

        self._update_heading_indicators()
        self._reposition_sorted_rows()
        self._persist_settings()

    def _reposition_sorted_rows(self) -> None:
        visible_iids = list(self.tree.get_children())
        visible_iids.sort(
            key=lambda iid: self._sort_key_for_row(
                self._row_cache[iid], self._sort_col
            ),
            reverse=self._sort_reverse,
        )
        for idx, iid in enumerate(visible_iids):
            self.tree.move(iid, "", idx)

    def _schedule_reposition(self) -> None:
        if self._sort_col == "rel_key" or self._reposition_after_id is not None:
            return
        self._reposition_after_id = self.root.after(
            150, self._run_scheduled_reposition
        )

    def _run_scheduled_reposition(self) -> None:
        self._reposition_after_id = None
        if self._sort_col != "rel_key":
            self._reposition_sorted_rows()

    def refresh_index_table(self) -> None:
        selected = set(self.tree.selection())
        children = self.tree.get_children()
        yview = self.tree.yview()[0] if children else 0.0

        for row_id in children:
            self.tree.delete(row_id)

        try:
            self._edit_notes_by_path = self.db.namer_edit_map_by_path()
        except Exception:
            self.logger.exception("Could not load the needs-editing queue")
            self._edit_notes_by_path = {}
        rows = [
            r for r in self.db.list_records() if self._row_matches_active_filter(r)
        ]
        rows.sort(
            key=lambda r: self._sort_key_for_row(r, self._sort_col),
            reverse=self._sort_reverse,
        )
        self._row_cache.clear()
        for r in rows:
            iid = str(r["wav_path"])
            self._row_cache[iid] = r
            self.tree.insert(
                "",
                tk.END,
                iid=iid,
                values=self._row_to_tree_values(r),
                tags=(self._determine_row_tag(r),),
            )

        restored = [iid for iid in selected if self.tree.exists(iid)]
        if restored:
            self.tree.selection_set(restored)
        if yview:
            self.tree.yview_moveto(yview)

    def _apply_row_update(self, r: dict[str, object]) -> None:
        iid = str(r["wav_path"])
        self._row_cache[iid] = r
        exists_in_tree = self.tree.exists(iid)

        if self._row_matches_active_filter(r):
            values = self._row_to_tree_values(r)
            tag = self._determine_row_tag(r)
            if exists_in_tree:
                self.tree.item(iid, values=values, tags=(tag,))
            else:
                self.tree.insert("", tk.END, iid=iid, values=values, tags=(tag,))
            if self._sort_col != "rel_key":
                self._schedule_reposition()
        elif exists_in_tree:
            self.tree.delete(iid)

    # ------------------------------------------------------------------
    # Tree Selection & Context Menu Handlers
    # ------------------------------------------------------------------

    def _get_selected_records(self) -> list[dict[str, object]]:
        records: list[dict[str, object]] = []
        for iid in self.tree.selection():
            rec = self._row_cache.get(iid) or self.db.get_record(iid)
            if rec is not None:
                records.append(rec)
        return records

    def _on_select_all_rows(self, _event: tk.Event) -> str:
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def _on_f5_scan(self) -> None:
        if self.advanced_mode_var.get() and not self.is_busy:
            self.start_scan(deep_verify=False)

    def _on_ctrl_f_focus(self, _event: tk.Event) -> str | None:
        if self.advanced_mode_var.get():
            self.search_entry.focus_set()
            self.search_entry.select_range(0, tk.END)
            return "break"
        return None

    def _on_tree_right_click(self, event: tk.Event) -> None:
        row_id = self.tree.identify_row(event.y)
        if not row_id:
            return
        if row_id not in self.tree.selection():
            self.tree.selection_set(row_id)

        records = self._get_selected_records()
        if not records:
            return

        has_any_active = not self.is_busy
        single = len(records) == 1
        has_renameable_mp3 = any(
            bool(r.get("old_mp3_path")) and Path(str(r.get("old_mp3_path"))).exists()
            for r in records
        )
        can_convert_any = any(
            Path(str(r["wav_path"])).exists() for r in records
        )
        has_taggable_output = any(
            Path(str(r.get("mp3_path") or "")).is_file()
            and Path(str(r.get("mp3_path") or "")).suffix.lower()
            in SUPPORTED_TAG_EXTENSIONS
            for r in records
        )
        has_transcribable = any(
            Path(str(r.get("mp3_path") or "")).is_file()
            or Path(str(r["wav_path"])).is_file()
            for r in records
        )

        self.tree_menu.entryconfigure(
            "Convert Selected File(s)",
            state=tk.NORMAL if (has_any_active and can_convert_any) else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Force Re-Convert Selected",
            state=tk.NORMAL if (has_any_active and can_convert_any) else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Edit MP3 Metadata / Add to Set…",
            state=tk.NORMAL if (has_any_active and has_taggable_output) else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Transcribe & Embed Transcript…",
            state=tk.NORMAL if (has_any_active and has_transcribable) else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Rename Old MP3 to Match Source",
            state=tk.NORMAL if (has_any_active and has_renameable_mp3) else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Compute / Verify SHA-256 Checksum",
            state=tk.NORMAL if has_any_active else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Refresh Status",
            state=tk.NORMAL if has_any_active else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Inspect Details...",
            state=tk.NORMAL if single else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Reveal Source in File Manager",
            state=tk.NORMAL if single else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Reveal MP3 in File Manager",
            state=tk.NORMAL if single else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Copy",
            state=tk.NORMAL if single else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Mark as Pending",
            state=tk.NORMAL if has_any_active else tk.DISABLED,
        )
        self.tree_menu.entryconfigure(
            "Remove Entry from Index",
            state=tk.NORMAL if has_any_active else tk.DISABLED,
        )

        try:
            self.tree_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.tree_menu.grab_release()

    def _open_details_dialog(self, record: dict[str, object]) -> None:
        LectureDetailsDialog(
            self.root,
            record,
            self._open_folder,
            self._reveal_file,
            on_edit_metadata=lambda rec: self._open_metadata_editor(
                initial_files=[Path(str(rec["mp3_path"]))]
            ),
        )

    def _on_tree_double_click(self, event: tk.Event) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        record = self._row_cache.get(iid) or self.db.get_record(iid)
        if record:
            self._open_details_dialog(record)

    def _ctx_inspect_selected(self) -> None:
        records = self._get_selected_records()
        if len(records) == 1:
            self._open_details_dialog(records[0])

    def _ctx_edit_metadata(self) -> None:
        records = self._get_selected_records()
        files = [
            Path(str(r.get("mp3_path") or ""))
            for r in records
            if Path(str(r.get("mp3_path") or "")).is_file()
        ]
        if not files:
            messagebox.showinfo(
                "No Converted Outputs",
                "Convert the selected source file(s) first so there are output files to tag.",
            )
            return
        self._open_metadata_editor(initial_files=files)

    def _ctx_transcribe_selected(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        records = self._get_selected_records()
        targets: list[Path] = []
        for r in records:
            mp3_p = Path(str(r.get("mp3_path") or ""))
            wav_p = Path(str(r.get("wav_path") or ""))
            if mp3_p.is_file():
                targets.append(mp3_p)
            elif wav_p.is_file():
                targets.append(wav_p)
        if not targets:
            return

        def _start(opts: TranscriptionOptions) -> None:
            self.transcription_opts = opts
            self._persist_settings()
            self.cancel_event.clear()
            self._job_started_at = time.monotonic()
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate", value=0)
            self.progress_percent_var.set("0%")
            self.progress_eta_var.set("")
            self._set_busy(True, "Starting sequential transcription...")
            self.worker_thread = threading.Thread(
                target=run_transcription_job,
                args=(
                    targets,
                    opts,
                    self.db,
                    self.logger,
                    self.ui_queue,
                    self.cancel_event,
                    find_ffmpeg_executable() or "ffmpeg",
                ),
                daemon=True,
            )
            self.worker_thread.start()

        TranscriptionDialog(
            self.root,
            self.transcription_opts,
            run_button_label=f"Transcribe {len(targets)} File(s)",
            on_confirm=_start,
        )

    def _ctx_reveal_wav(self) -> None:
        records = self._get_selected_records()
        if records:
            self._reveal_file(Path(str(records[0]["wav_path"])))

    def _ctx_reveal_mp3(self) -> None:
        records = self._get_selected_records()
        if records:
            self._reveal_file(Path(str(records[0]["mp3_path"])))

    def _ctx_copy_field(self, field: str) -> None:
        records = self._get_selected_records()
        if not records:
            return
        r = records[0]
        if field == "error_or_notes":
            val = str(r.get("last_error") or r.get("notes") or "")
        else:
            val = str(r.get(field) or "")
        self.root.clipboard_clear()
        self.root.clipboard_append(val)

    def _ctx_mark_pending(self) -> None:
        if self.is_busy:
            return
        records = self._get_selected_records()
        if not records:
            return
        now = self.db.now_iso()
        updates = []
        for r in records:
            updates.append(
                {
                    **r,
                    "status": "pending",
                    "notes": "Marked pending manually",
                    "last_error": None,
                    "updated_at": now,
                }
            )
        self.db.batch_upsert(updates)
        self.refresh_index_table()

    def _ctx_remove_selected(self) -> None:
        if self.is_busy:
            return
        records = self._get_selected_records()
        if not records:
            return
        if len(records) > 1:
            if not messagebox.askyesno(
                "Remove Entries",
                f"Remove {len(records)} selected entries from the SQLite index?\n"
                "(No .wav or .mp3 files on disk will be deleted.)",
            ):
                return
        wav_paths = [str(r["wav_path"]) for r in records]
        deleted = self.db.delete_records(wav_paths)
        self.logger.info("Removed %d entry/entries from SQLite index.", deleted)
        self.refresh_index_table()

    def _ctx_rename_matched_mp3(self) -> None:
        if self.is_busy:
            return
        records = self._get_selected_records()
        renamed_count = 0
        now = self.db.now_iso()
        updates: list[dict[str, object]] = []

        for r in records:
            old_mp3_str = str(r.get("old_mp3_path") or "")
            new_mp3_str = str(r.get("mp3_path") or "")
            if not old_mp3_str or not new_mp3_str:
                continue
            old_mp3 = Path(old_mp3_str)
            new_mp3 = Path(new_mp3_str)
            if not old_mp3.exists():
                continue
            if new_mp3.exists():
                messagebox.showwarning(
                    "Destination Exists",
                    f"Cannot rename MP3 because target already exists:\n{new_mp3}",
                )
                continue
            try:
                new_mp3.parent.mkdir(parents=True, exist_ok=True)
                old_mp3.replace(new_mp3)
                mp3_size = new_mp3.stat().st_size
                mp3_sum = (
                    compute_sha256_cancellable(new_mp3)
                    if not is_cloud_only_path(new_mp3)
                    else str(r.get("mp3_checksum") or "")
                )
                updates.append(
                    {
                        **r,
                        "mp3_size": mp3_size,
                        "mp3_checksum": mp3_sum or str(r.get("mp3_checksum") or ""),
                        "status": "converted",
                        "file_state": "renamed_pair",
                        "old_mp3_path": "",
                        "notes": f"Renamed MP3 from {old_mp3.name} to {new_mp3.name}",
                        "last_error": None,
                        "updated_at": now,
                    }
                )
                renamed_count += 1
                self.logger.info("Renamed MP3: %s -> %s", old_mp3, new_mp3)
            except OSError as exc:
                messagebox.showerror(
                    "Rename Failed",
                    f"Could not rename MP3:\n{old_mp3}\n->\n{new_mp3}\n\n{exc}",
                )

        if updates:
            self.db.batch_upsert(updates)
            self.refresh_index_table()
            self.current_file_var.set(f"Renamed {renamed_count} MP3 file(s)")

    def _ctx_refresh_selected(self, deep_verify: bool) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        records = self._get_selected_records()
        if not records:
            return

        if deep_verify:
            cloud_items = [
                r for r in records if is_cloud_only_path(Path(str(r["wav_path"])))
            ]
            if cloud_items:
                messagebox.showinfo(
                    "OneDrive Cloud-Only Files",
                    f"{len(cloud_items)} selected file(s) are cloud-only on OneDrive.\n"
                    "Their placeholders will NOT be downloaded during checksum verification.",
                )

        paths = [Path(str(r["wav_path"])) for r in records]
        base_dir = common_source_root(paths) or paths[0].parent
        raw_out = self.output_dir_var.get().strip()
        output_path = normalize_path(raw_out)

        options = self._build_options(base_dir, output_path)
        self.cancel_event.clear()
        self._job_started_at = time.monotonic()
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate", value=0)
        self.progress_percent_var.set("0%")
        self.progress_eta_var.set("")
        self._last_output_dir = output_path or base_dir
        self.open_output_btn.configure(state=tk.DISABLED)
        self._set_busy(
            True,
            "Verifying checksums..." if deep_verify else "Refreshing selected rows...",
        )
        self.worker_thread = threading.Thread(
            target=scan_wav_files_into_index,
            args=(
                options,
                self.db,
                self.logger,
                self.ui_queue,
                self.cancel_event,
                deep_verify,
                paths,
            ),
            daemon=True,
        )
        self.worker_thread.start()

    def _ctx_convert_selected(self, force: bool) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return
        ffmpeg_exe = find_ffmpeg_executable()
        if not ffmpeg_exe:
            messagebox.showerror(
                "ffmpeg Not Found",
                "Could not find ffmpeg in PATH or the application's bin folder.",
            )
            return

        records = self._get_selected_records()
        if not records:
            return

        existing_records = [
            r for r in records if Path(str(r["wav_path"])).exists()
        ]
        target_paths = [Path(str(r["wav_path"])) for r in existing_records]
        if not target_paths:
            messagebox.showwarning(
                "Files Not Found",
                "None of the selected source files currently exist on disk.",
            )
            return

        cloud_targets = [p for p in target_paths if is_cloud_only_path(p)]
        allow_cloud = self.allow_cloud_var.get()
        if cloud_targets and not allow_cloud:
            if not messagebox.askyesno(
                "OneDrive Cloud-Only File(s)",
                f"{len(cloud_targets)} selected file(s) are cloud-only on OneDrive.\n"
                "Converting them will trigger OneDrive to download their audio data.\n\n"
                "Proceed and download?",
            ):
                return
            allow_cloud = True

        src_root = self._active_source_root()
        if src_root is None or not src_root.exists():
            src_root = common_source_root(target_paths) or target_paths[0].parent

        raw_out = self.output_dir_var.get().strip()
        output_path = normalize_path(raw_out)
        if output_path is not None:
            try:
                output_path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                messagebox.showerror("Invalid Output Folder", str(exc))
                return

        # Bug Fix #8: preserve indexed numbered mp3_path when re-converting
        # selected rows from a custom-pattern batch.
        target_dests: dict[Path, Path] | None = None
        if self.naming_mode_var.get() == "custom":
            target_dests = {
                Path(str(r["wav_path"])).resolve(): Path(str(r["mp3_path"]))
                for r in existing_records
                if str(r.get("mp3_path") or "").strip()
            }

        self._persist_settings()
        options = self._build_options(
            src_root,
            output_path,
            ffmpeg_exe=ffmpeg_exe,
            force_override=force,
            allow_cloud_override=allow_cloud,
        )
        self._launch_conversion_thread(
            options,
            target_files=target_paths,
            target_destinations=target_dests,
        )

    # ------------------------------------------------------------------
    # Validation, Scan & Conversion Launchers
    # ------------------------------------------------------------------

    def _get_validated_input(
        self, require_folder: bool = False
    ) -> tuple[Path, Path | None, list[Path] | None] | None:
        raw_src = self.source_path_var.get().strip()
        source_path = normalize_path(raw_src)
        mode = self.target_mode_var.get()

        if require_folder:
            # Bug Fix #9: handle "files" mode via common_source_root instead of
            # trying to stat "N source files selected".
            if mode == "files":
                existing = [p for p in self.selected_wav_files if p.is_file()]
                if not existing:
                    messagebox.showerror(
                        "No Source Files Selected",
                        "Please choose one or more existing .wav or .flac files.",
                    )
                    return None
                root_dir = common_source_root(existing)
                if root_dir is None or not root_dir.is_dir():
                    messagebox.showerror(
                        "No Shared Folder",
                        "Selected source files live on different drives and have no shared folder to scan.",
                    )
                    return None
                source_path = root_dir
                target_files = None
            else:
                if source_path is None or not source_path.exists():
                    messagebox.showerror(
                        "Invalid Source Folder",
                        f"Please select a valid source folder.\n{source_path or '(empty)'}",
                    )
                    return None
                if source_path.is_file():
                    source_path = source_path.parent
                target_files = None
        elif mode == "file":
            if (
                source_path is None
                or not source_path.exists()
                or not source_path.is_file()
                or source_path.suffix.lower() not in SOURCE_AUDIO_SUFFIXES
            ):
                messagebox.showerror(
                    "Invalid Audio File",
                    "Please choose an existing .wav or .flac file.\n"
                    f"{source_path or '(empty)'}",
                )
                return None
            target_files = [source_path]
            source_path = source_path.parent
        elif mode == "files":
            existing = [p for p in self.selected_wav_files if p.is_file()]
            if not existing:
                messagebox.showerror(
                    "No Source Files Selected",
                    "Please choose one or more existing .wav or .flac files.",
                )
                return None
            target_files = existing
            source_path = common_source_root(existing) or existing[0].parent
        else:
            if source_path is None or not source_path.exists() or not source_path.is_dir():
                messagebox.showerror(
                    "Invalid Source Folder",
                    f"Please choose a valid existing source folder.\n{source_path or '(empty)'}",
                )
                return None
            target_files = None

        raw_out = (
            self.output_dir_var.get().strip()
            if self.advanced_mode_var.get()
            else ""
        )
        output_path = normalize_path(raw_out)
        if output_path is not None:
            try:
                output_path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                messagebox.showerror(
                    "Invalid Output Folder",
                    f"Cannot create output directory:\n{output_path}\n\n{exc}",
                )
                return None

        return source_path, output_path, target_files

    def _build_options(
        self,
        source_path: Path,
        output_path: Path | None,
        ffmpeg_exe: str = "ffmpeg",
        force_override: bool | None = None,
        allow_cloud_override: bool | None = None,
    ) -> ConversionOptions:
        if not self.advanced_mode_var.get():
            basic = PRESET_BY_ID["basic"]
            return ConversionOptions(
                source_path=source_path,
                output_path=None,
                preset_id=basic.preset_id,
                quality=basic.quality,
                channels=basic.channels,
                sample_rate=basic.sample_rate,
                audio_filter=basic.audio_filter,
                force=(False if force_override is None else force_override),
                allow_cloud_download=(
                    self.allow_cloud_var.get()
                    if allow_cloud_override is None
                    else allow_cloud_override
                ),
                left_channel_only=False,
                workers=DEFAULT_WORKERS,
                ffmpeg_exe=ffmpeg_exe,
                output_format="mp3",
                keep_flac=bool(self.keep_flac_var.get()),
                flac_compression=str(self.flac_compression_var.get() or "5"),
                archive_apply_filters=bool(self.archive_filters_var.get()),
                delete_wav_after_verify=bool(self.delete_wav_var.get()),
                metadata_autofill=bool(
                    self.settings.get("metadata_autofill", True)
                ),
                naming_mode=self.naming_mode_var.get(),
                naming_pattern=self.naming_pattern_var.get(),
                naming_start=self._naming_int(self.naming_start_var, 1, 0, 999999),
                naming_step=self._naming_int(self.naming_step_var, 1, 1, 10000),
                naming_digits=self._naming_int(self.naming_digits_var, 1, 1, 8),
            )

        try:
            workers = max(1, min(16, int(self.workers_var.get())))
        except (tk.TclError, ValueError):
            workers = DEFAULT_WORKERS
        preset_id = PRESET_ID_BY_LABEL.get(self.preset_label_var.get(), "custom")
        fmt = OUTPUT_FORMAT_BY_LABEL.get(
            self.output_format_var.get(), get_output_format(DEFAULT_OUTPUT_FORMAT)
        )
        quality = self.quality_var.get()
        if quality not in fmt.quality_choices:
            quality = fmt.default_quality

        embed_meta = bool(self.embed_metadata_var.get())
        tpl_meta = self.metadata_template if embed_meta else None
        if embed_meta and self.active_set_id:
            active_set = self.db.get_album_set(self.active_set_id)
            if active_set is not None:
                tpl_meta = active_set.to_metadata()

        tr_opts: TranscriptionOptions | None = None
        if self.transcribe_enabled_var.get():
            tr_opts = TranscriptionOptions(
                enabled=True,
                backend=self.transcription_opts.backend,
                model_name=self.transcription_opts.model_name,
                model_path=self.transcription_opts.model_path,
                whisper_cli_exe=self.transcription_opts.whisper_cli_exe,
                language=self.transcription_opts.language,
                embed_in_mp3=self.transcription_opts.embed_in_mp3,
                export_srt=self.transcription_opts.export_srt,
                export_txt=self.transcription_opts.export_txt,
                api_base_url=self.transcription_opts.api_base_url,
                api_key=self.transcription_opts.api_key,
                api_model=self.transcription_opts.api_model,
            )

        return ConversionOptions(
            source_path=source_path,
            output_path=output_path,
            preset_id=preset_id,
            quality=quality,
            channels=CHANNEL_CHOICES.get(self.channels_label_var.get(), 1),
            sample_rate=SAMPLE_RATE_CHOICES.get(
                self.sample_rate_label_var.get(), "source"
            ),
            audio_filter=self.audio_filter_var.get().strip(),
            force=(
                self.force_reconvert_var.get()
                if force_override is None
                else force_override
            ),
            allow_cloud_download=(
                self.allow_cloud_var.get()
                if allow_cloud_override is None
                else allow_cloud_override
            ),
            left_channel_only=bool(self.left_channel_only_var.get()),
            workers=workers,
            ffmpeg_exe=ffmpeg_exe,
            output_format=fmt.format_id,
            keep_flac=bool(self.keep_flac_var.get()),
            flac_compression=(
                str(self.flac_compression_var.get())
                if str(self.flac_compression_var.get()).isdigit()
                and 0 <= int(str(self.flac_compression_var.get())) <= 12
                else "5"
            ),
            archive_apply_filters=bool(self.archive_filters_var.get()),
            delete_wav_after_verify=bool(self.delete_wav_var.get()),
            metadata_autofill=bool(self.settings.get("metadata_autofill", True)),
            naming_mode=self.naming_mode_var.get(),
            naming_pattern=self.naming_pattern_var.get(),
            naming_start=self._naming_int(self.naming_start_var, 1, 0, 999999),
            naming_step=self._naming_int(self.naming_step_var, 1, 1, 10000),
            naming_digits=self._naming_int(self.naming_digits_var, 1, 1, 8),
            embed_metadata=embed_meta,
            metadata_template=tpl_meta,
            metadata_auto_track=bool(self.metadata_auto_track_var.get()),
            metadata_track_start=self.metadata_track_start,
            metadata_title_from_filename=self.metadata_title_from_filename,
            metadata_set_id=self.active_set_id if embed_meta else "",
            transcription=tr_opts,
        )

    def start_scan(self, deep_verify: bool = False) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return

        validated = self._get_validated_input(require_folder=True)
        if validated is None:
            return
        source_path, output_path, _ = validated
        self._persist_settings()

        self.cancel_event.clear()
        self._job_started_at = time.monotonic()
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate", value=0)
        self.progress_percent_var.set("0%")
        self.progress_eta_var.set("")
        self._last_output_dir = output_path or source_path
        self.open_output_btn.configure(state=tk.DISABLED)
        self._set_busy(
            True,
            "Verifying SHA-256 checksums..."
            if deep_verify
            else "Scanning source folder...",
        )

        options = self._build_options(source_path, output_path)
        self.worker_thread = threading.Thread(
            target=scan_wav_files_into_index,
            args=(
                options,
                self.db,
                self.logger,
                self.ui_queue,
                self.cancel_event,
                deep_verify,
                None,
            ),
            daemon=True,
        )
        self.worker_thread.start()

    def start_conversion(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return

        ffmpeg_exe = find_ffmpeg_executable()
        if not ffmpeg_exe:
            messagebox.showerror(
                "ffmpeg Not Found",
                "Could not find ffmpeg in PATH or the application's bin folder.\n"
                "Please install ffmpeg and restart or add it to PATH.",
            )
            return

        validated = self._get_validated_input(require_folder=False)
        if validated is None:
            return
        source_path, output_path, target_files = validated

        # The cloud-only checkbox is available in both modes, so honour it
        # directly; if it is off the user is prompted below.
        allow_cloud_enabled = self.allow_cloud_var.get()
        allow_cloud_override: bool | None = None
        if target_files is not None and not allow_cloud_enabled:
            cloud_files = [p for p in target_files if is_cloud_only_path(p)]
            if cloud_files:
                if len(cloud_files) == 1:
                    question = (
                        f"'{cloud_files[0].name}' is currently cloud-only on OneDrive.\n"
                        "Converting it will download the audio data from OneDrive."
                    )
                else:
                    question = (
                        f"{len(cloud_files)} selected files are cloud-only on OneDrive.\n"
                        "Converting them will download their audio data from OneDrive."
                    )
                if not messagebox.askyesno(
                    "OneDrive Cloud-Only Files",
                    question + "\n\nProceed and download?",
                ):
                    return
                allow_cloud_override = True

        self._persist_settings()
        options = self._build_options(
            source_path,
            output_path,
            ffmpeg_exe=ffmpeg_exe,
            allow_cloud_override=allow_cloud_override,
        )
        self._launch_conversion_thread(options, target_files=target_files)

    def _launch_conversion_thread(
        self,
        options: ConversionOptions,
        target_files: list[Path] | None,
        target_destinations: dict[Path, Path] | None = None,
    ) -> None:
        self.cancel_event.clear()
        self._job_started_at = time.monotonic()
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate", value=0)
        self.progress_percent_var.set("0%")
        self.progress_eta_var.set("")
        self._last_output_dir = options.output_path or options.source_path
        self.open_output_btn.configure(state=tk.DISABLED)
        self._set_busy(True, "Preparing conversion...")

        self.worker_thread = threading.Thread(
            target=run_conversion_job,
            args=(
                options,
                self.db,
                self.logger,
                self.ui_queue,
                self.cancel_event,
                target_files,
                target_destinations,
            ),
            daemon=True,
        )
        self.worker_thread.start()

    def cancel_job(self) -> None:
        self.cancel_event.set()
        self.cancel_btn.configure(state=tk.DISABLED)
        self.current_file_var.set("Cancelling...")
        self.logger.warning("Cancellation requested; terminating active tasks...")

    def _on_close(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            if not messagebox.askyesno(
                "Job In Progress",
                "A scan or conversion is still running. Cancel it and exit?",
            ):
                return
            self.cancel_event.set()
            self.worker_thread.join(timeout=3.5)

        if self._namer_dialog is not None and self._namer_dialog.winfo_exists():
            self._namer_dialog._handle_close()
            if self._namer_dialog is not None and self._namer_dialog.winfo_exists():
                return

        self._background_cancel_event.set()
        if (
            self._background_thread is not None
            and self._background_thread.is_alive()
        ):
            self._background_thread.join(timeout=3.5)

        if self._poll_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._poll_after_id)
        for after_id in (
            self._search_after_id,
            self._reposition_after_id,
            self._progress_reset_after_id,
            self._settings_after_id,
            self._namer_startup_after_id,
            self._namer_drive_after_id,
            self._background_after_id,
        ):
            if after_id is not None:
                with contextlib.suppress(Exception):
                    self.root.after_cancel(after_id)
        self._persist_settings()
        with contextlib.suppress(Exception):
            logging.shutdown()
        self.root.destroy()

    def _report_callback_exception(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: TracebackType | None,
    ) -> None:
        """Route Tkinter callback failures to the log instead of stderr."""
        self.logger.error(
            "Unhandled Tkinter callback exception",
            exc_info=(exc_type, exc_value, exc_traceback),
        )

    def _poll_queues(self) -> None:
        new_lines = []
        while True:
            try:
                new_lines.append(self.log_queue.get_nowait())
            except queue.Empty:
                break

        if new_lines:
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.insert(tk.END, "\n".join(new_lines) + "\n")
            line_count = int(self.log_text.index("end-1c").split(".")[0])
            if line_count > MAX_LOG_WIDGET_LINES:
                excess = line_count - MAX_LOG_WIDGET_LINES
                self.log_text.delete("1.0", f"{excess + 1}.0")
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)

        messages: list[tuple] = []
        while True:
            try:
                messages.append(self.ui_queue.get_nowait())
            except queue.Empty:
                break

        last_progress_index: dict[str, int] = {}
        for idx, msg in enumerate(messages):
            if msg[0] in ("scan_progress", "encode_progress"):
                last_progress_index[msg[0]] = idx

        for idx, msg in enumerate(messages):
            kind = msg[0]
            if kind in last_progress_index and last_progress_index[kind] != idx:
                continue
            if kind == "init_progress":
                self.progress_bar.configure(maximum=100, value=0)
                self.progress_percent_var.set("0%")
                self.progress_eta_var.set("")
            elif kind == "scan_progress":
                self._update_progress_display(float(msg[1]))
            elif kind == "encode_progress":
                overall, _completed, s = msg[1], msg[2], msg[3]
                self._update_progress_display(float(overall))
                self.summary_var.set(format_stats_text(s))
            elif kind == "current":
                if not self.cancel_event.is_set():
                    self.current_file_var.set(str(msg[1]))
            elif kind == "stats":
                s = msg[1]
                self.summary_var.set(format_stats_text(s))
            elif kind == "progress":
                _step, fraction, s, rec = msg[1], msg[2], msg[3], msg[4]
                self._update_progress_display(float(fraction))
                self.summary_var.set(format_stats_text(s))
                if rec is not None:
                    self._apply_row_update(rec)
            elif kind == "scan_done":
                summary = msg[1]
                self.progress_bar.stop()
                self.progress_eta_var.set("")
                if self.cancel_event.is_set():
                    status = f"Scan cancelled ({summary['indexed']} indexed)"
                else:
                    self._update_progress_display(1.0)
                    self.progress_eta_var.set("")
                    status = (
                        f"Scan finished: {summary['indexed']} indexed | "
                        f"Cloud-only: {summary['cloud_only']} | "
                        f"Altered: {summary['altered']} | "
                        f"Renamed: {summary['renamed']} | "
                        f"Missing: {summary['missing']}"
                    )
                self._set_busy(False, status)
                self.refresh_index_table()
                if (
                    self._last_output_dir is not None
                    and self._last_output_dir.exists()
                ):
                    self.open_output_btn.configure(state=tk.NORMAL)
                self._schedule_progress_reset()
            elif kind == "transcribe_done":
                stats = msg[1]
                self.progress_bar.stop()
                self.progress_eta_var.set("")
                if self.cancel_event.is_set():
                    status = "Transcription cancelled"
                else:
                    self._update_progress_display(1.0)
                    status = (
                        f"Transcription finished — {stats['succeeded']} succeeded, "
                        f"{stats['failed']} failed"
                    )
                self._set_busy(False, status)
                self.refresh_index_table()
                self._schedule_progress_reset()
            elif kind == "done":
                s = msg[1]
                self.summary_var.set(format_stats_text(s))
                self.progress_eta_var.set("")
                if self.cancel_event.is_set():
                    status = "Cancelled"
                elif s["found"] == 0:
                    status = "No audio files found"
                else:
                    self._update_progress_display(1.0)
                    self.progress_eta_var.set("")
                    status = (
                        f"Finished — {s['converted']} converted, "
                        f"{s['skipped']} skipped"
                    )
                    if s.get("cloud_skipped"):
                        status += f", {s['cloud_skipped']} cloud-only skipped"
                    if s["failed"]:
                        status += f", {s['failed']} failed"
                self._set_busy(False, status)
                self.refresh_index_table()
                if (
                    self._last_output_dir is not None
                    and self._last_output_dir.exists()
                ):
                    self.open_output_btn.configure(state=tk.NORMAL)
                self._schedule_progress_reset()
                self._notify_conversion_finished(s)

        self._poll_after_id = self.root.after(100, self._poll_queues)


def _hide_private_console_window() -> None:
    """Hide a console created just for this process on Windows.

    A console shared with the user's terminal (``GetConsoleProcessList`` has
    more than one process) is left alone.  This complements the console-free
    ``run_chapelsound.pyw`` launcher for double-clicked ``.py`` launches.
    """
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        pids = (wintypes.DWORD * 8)()
        if kernel32.GetConsoleProcessList(pids, len(pids)) != 1:
            return
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:
        # Console suppression is cosmetic; never prevent startup.
        pass


def main() -> None:
    """Launch the ChapelSound Tkinter GUI."""
    _hide_private_console_window()
    paths = init_runtime_paths(migrate_legacy=True)
    root_window = tk.Tk()
    LectureConverterApp(root_window, runtime_paths=paths)
    root_window.mainloop()
