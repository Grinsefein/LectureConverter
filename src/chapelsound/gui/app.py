"""Main Tkinter application window for ChapelSound LectureConverter."""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import re
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from types import TracebackType
from typing import ClassVar

from chapelsound.background_index import detect_source_index_changes
from chapelsound.config import (
    APP_DIR,
    CHANNEL_CHOICES,
    CHANNEL_TO_LABEL,
    DEFAULT_NAMER_MIN_KEEP_SECONDS,
    DEFAULT_OUTPUT_FORMAT,
    DEFAULT_WORKERS,
    MAX_LOG_WIDGET_LINES,
    OUTPUT_FORMAT_BY_LABEL,
    PRESET_BY_ID,
    PRESET_ID_BY_LABEL,
    SAMPLE_RATE_CHOICES,
    SAMPLE_RATE_TO_LABEL,
    RuntimePaths,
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
    build_preflight_summary,
    common_source_root,
    find_source_files,
    format_stats_sentence,
    is_cloud_only_path,
    normalize_path,
    open_folder_in_file_manager,
    reveal_file_in_file_manager,
)
from chapelsound.gui.dialogs import PreflightDialog
from chapelsound.gui.loudness_dialog import LoudnessDialog
from chapelsound.gui.manual import (
    ManualDialog,
    open_manual_in_browser,
    write_manual_markdown,
)
from chapelsound.gui.namer_inspection import (
    NamerInspectionDialog,
    NamerSettingsDialog,
)
from chapelsound.gui.tabs.convert import ConvertTabMixin
from chapelsound.gui.tabs.library import LibraryTabMixin
from chapelsound.gui.tabs.log import LogTabMixin
from chapelsound.gui.tabs.settings import SettingsTabMixin
from chapelsound.gui.theme import available_theme_names
from chapelsound.models import (
    AlbumSet,
    AudioMetadata,
    ConversionOptions,
    TranscriptionOptions,
)
from chapelsound.namer.executor import expire_public_testimonies
from chapelsound.namer.models import NamerConfig
from chapelsound.scanner import scan_wav_files_into_index


class LectureConverterApp(
    ConvertTabMixin,
    LibraryTabMixin,
    LogTabMixin,
    SettingsTabMixin,
):
    MODE_LABELS: ClassVar[dict[str, str]] = {
        "file": "One audio file",
        "files": "Several audio files",
        "folder": "A folder of audio files",
    }
    MODE_VALUES: ClassVar[dict[str, str]] = {
        label: mode for mode, label in MODE_LABELS.items()
    }
    STATUS_LABELS: ClassVar[dict[str, str]] = {
        "CONVERTED": "Done",
        "PENDING": "Waiting",
        "SKIPPED": "Skipped",
        "FAILED": "Failed",
        "MISSING": "Missing",
        "MOVED": "Moved",
    }
    STATUS_FILTER_LABELS: ClassVar[dict[str, str]] = {
        "All": "ALL",
        "Done": "CONVERTED",
        "Waiting": "PENDING",
        "Skipped": "SKIPPED",
        "Failed": "FAILED",
        "Missing": "MISSING",
        "Moved": "MOVED",
    }
    COLUMN_DEFS: ClassVar[tuple[tuple[str, str, int, str], ...]] = (
        ("rel_key", "Source file", 250, tk.W),
        ("status", "Status", 88, tk.CENTER),
        ("file_state", "Integrity", 135, tk.CENTER),
        ("wav_checksum", "SHA-256", 98, tk.CENTER),
        ("wav_size", "Source size", 90, tk.E),
        ("mp3_size", "Output size", 90, tk.E),
        ("preset_name", "Preset", 140, tk.W),
        ("meta_summary", "Album / tags", 180, tk.W),
        ("updated_at", "Updated", 135, tk.CENTER),
        ("notes", "Notes / error", 220, tk.W),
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
        self._preflight_after_id: str | None = None
        self._namer_dialog: NamerInspectionDialog | None = None
        self._namer_source_was_available: bool = self._is_namer_source_available()
        self._src_root_cache_key: tuple[str, str, tuple[str, ...]] | None = None
        self._src_root_cache: Path | None = None
        self._job_started_at: float | None = None
        self._last_output_dir: Path | None = None
        self._current_index = 0
        self._current_total = 0
        self._last_stats: dict[str, int] = {}
        self._failed_records: list[dict[str, str]] = []
        self._failed_keys: set[str] = set()
        self._delete_confirmed = False
        self._window_geometry = str(
            self.settings.get(
                "window_geometry", self.settings.get("advanced_geometry", "1080x760")
            )
        )
        self._active_tab = str(self.settings.get("active_tab", "convert"))
        self._last_browse_dir = str(self.settings.get("last_browse_dir", ""))
        self._simple_geometry = str(
            self.settings.get("simple_geometry", "1080x760")
        )
        self._advanced_geometry = str(
            self.settings.get("advanced_geometry", "1080x760")
        )

        self._row_cache: dict[str, dict[str, object]] = {}
        self._edit_notes_by_path: dict[str, str] = {}
        self._sets_by_label: dict[str, AlbumSet] = {}
        self._sort_col = str(self.settings["sort_col"])
        self._sort_reverse = bool(self.settings["sort_reverse"])

        # State Vars
        self.advanced_mode_var = tk.BooleanVar(
            value=bool(
                self.settings.get(
                    "advanced_panel_open", self.settings.get("advanced_mode", False)
                )
            )
        )
        self.background_index_var = tk.BooleanVar(
            value=bool(self.settings.get("background_index_enabled", True))
        )
        self.background_index_interval_var = tk.StringVar(
            value=str(self.settings.get("background_index_interval_seconds", 30))
        )
        self.target_mode_var = tk.StringVar(value=str(self.settings["target_mode"]))
        self.show_sha_var = tk.BooleanVar(
            value=bool(self.settings.get("show_sha256", False))
        )
        self.theme_var = tk.StringVar(
            value=(
                "Dark"
                if str(self.settings.get("theme", "light")).lower() == "dark"
                and "Dark" in available_theme_names()
                else "Light"
            )
        )
        self.confirm_delete_var = tk.BooleanVar(
            value=bool(self.settings.get("confirm_delete_wav", True))
        )
        self.show_preflight_var = tk.BooleanVar(
            value=bool(self.settings.get("show_preflight", True))
        )
        self.source_path_var = tk.StringVar(value=str(self.settings["source_path"]))
        self.output_dir_var = tk.StringVar(value=str(self.settings["output_dir"]))

        preset_id = str(self.settings["preset_id"])
        preset_obj = PRESET_BY_ID.get(preset_id, PRESET_BY_ID["basic"])
        self.preset_label_var = tk.StringVar(value=preset_obj.label)
        self.preset_desc_var = tk.StringVar(value=preset_obj.description)
        self.quality_var = tk.StringVar(value=str(self.settings["quality"]))
        self.quality_display_var = tk.StringVar(value="")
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
        self.workers_label_var = tk.StringVar(
            value=f"Speed: use {int(self.settings['workers'])} CPU cores"
        )
        self.keep_flac_var = tk.BooleanVar(
            value=bool(self.settings.get("keep_flac_archive", True))
        )
        self.delete_wav_var = tk.BooleanVar(
            value=bool(self.settings.get("delete_wav_after_verify", False))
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

        self.status_filter_var = tk.StringVar(value="All")
        self.state_filter_var = tk.StringVar(value="ALL")
        self.search_var = tk.StringVar(value="")
        self.current_folder_only_var = tk.BooleanVar(
            value=bool(self.settings["current_folder_only"])
        )

        self.ffmpeg_preview_var = tk.StringVar(value="")
        self.summary_var = tk.StringVar(value=format_stats_sentence({}))
        self.current_file_var = tk.StringVar(value="Ready")
        self.progress_line_var = tk.StringVar(value="Ready")
        self.failure_var = tk.StringVar(value="")
        self.preflight_var = tk.StringVar(
            value="Choose a source file or folder to begin."
        )
        self.progress_percent_var = tk.StringVar(value="0%")
        self.progress_eta_var = tk.StringVar(value="")

        self._build_ui()
        self._apply_theme()
        self._configure_tree_tags()
        self._update_heading_indicators()
        self._refresh_set_selector()
        self._apply_mode_visibility(initial=True)
        self._update_sha_column()
        initial_format = self._current_format()
        self.format_description_var.set(initial_format.description)
        self._update_quality_controls()
        self._update_workers_label()
        self._update_ffmpeg_preview()
        self._update_naming_preview()
        self._update_preflight_summary()
        self.refresh_index_table()

        self.source_path_var.trace_add(
            "write", lambda *_args: self._on_source_path_changed()
        )
        self._update_start_button_state()

        self._bind_shortcuts()
        self._restore_window_geometry()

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
        self._namer_startup_after_id = self.root.after(
            250, self._run_startup_namer_tasks
        )
        self._schedule_background_tick(1500)

    def _build_ui(self) -> None:
        self._build_menubar()
        self.root.minsize(760, 560)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        self.convert_tab = ttk.Frame(self.notebook, padding=(10, 8))
        self.library_tab = ttk.Frame(self.notebook, padding=(10, 8))
        self.log_tab = ttk.Frame(self.notebook, padding=(10, 8))
        self.settings_tab = ttk.Frame(self.notebook, padding=(10, 8))
        self.notebook.add(self.convert_tab, text="Convert")
        self.notebook.add(self.library_tab, text="Library")
        self.notebook.add(self.log_tab, text="Log")
        self.notebook.add(self.settings_tab, text="Settings")

        self._build_convert_tab(self.convert_tab)
        self._build_library_tab(self.library_tab)
        self._build_log_tab(self.log_tab)
        self._build_settings_tab(self.settings_tab)

        tab_names = ("convert", "library", "log", "settings")
        index = (
            tab_names.index(self._active_tab)
            if self._active_tab in tab_names
            else 0
        )
        self.notebook.select(index)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _build_menubar(self) -> None:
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

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-Return>", lambda _event: self.start_conversion())
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<F1>", lambda _e: self._open_user_manual())
        self.root.bind("<F5>", lambda _e: self._on_f5_scan())
        self.root.bind("<Control-f>", self._on_ctrl_f_focus)
        self.root.bind("<Control-F>", self._on_ctrl_f_focus)
        self.root.bind("<Control-l>", lambda _e: self._open_loudness_checker())
        self.root.bind("<Control-L>", lambda _e: self._open_loudness_checker())
        self.root.bind(
            "<Control-comma>", lambda _e: self._select_tab("settings")
        )
        self.root.bind("<Control-o>", lambda _e: self._browse_source_files())
        self.root.bind("<Control-O>", lambda _e: self._browse_source_dir())
        for index in range(4):
            self.root.bind(
                f"<Control-Key-{index + 1}>",
                lambda _e, i=index: self.notebook.select(i),
            )

    def _select_tab(self, name: str) -> None:
        names = ("convert", "library", "log", "settings")
        if name in names:
            self.notebook.select(names.index(name))

    def _on_tab_changed(self, _event: tk.Event | None = None) -> None:
        current = self.notebook.index(self.notebook.select())
        names = ("convert", "library", "log", "settings")
        self._active_tab = names[current]
        self._schedule_persist_settings()

    def _restore_window_geometry(self) -> None:
        width, height, suffix = self._geometry_size(self._window_geometry)
        if not width or not height:
            width, height = 1080, 760
        max_w = max(760, self.root.winfo_screenwidth() - 80)
        max_h = max(560, self.root.winfo_screenheight() - 120)
        width = min(max(760, width), max_w)
        height = min(max(560, height), max_h)
        self.root.geometry(f"{width}x{height}{suffix}")
        self.root.after_idle(self._remember_geometry)

    def _remember_geometry(self) -> None:
        with contextlib.suppress(tk.TclError):
            self._window_geometry = self.root.geometry()


    @staticmethod
    def _geometry_size(geometry: str) -> tuple[int, int, str]:
        match = re.match(r"^(\d+)x(\d+)([+-]\d+[+-]\d+)?", geometry or "")
        if not match:
            return 0, 0, ""
        return int(match.group(1)), int(match.group(2)), match.group(3) or ""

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
            "Ctrl+1…4     Convert / Library / Log / Settings tabs\n"
            "Ctrl+L       Audio Content Checker\n"
            "Ctrl+,       Settings tab",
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

        with contextlib.suppress(Exception):
            self._set_convert_busy(busy)
        with contextlib.suppress(Exception):
            self._set_library_busy(busy)
        with contextlib.suppress(Exception):
            self._set_settings_busy(busy)

        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        self._update_start_button_state()
        if status_text is not None:
            self.current_file_var.set(status_text)
            self.progress_line_var.set(status_text)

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
            "advanced_panel_open": bool(self.advanced_mode_var.get()),
            "window_geometry": cur_geo or self._window_geometry,
            "active_tab": self._active_tab,
            "theme": self.theme_var.get().lower(),
            "show_sha256": bool(self.show_sha_var.get()),
            "confirm_delete_wav": bool(self.confirm_delete_var.get()),
            "show_preflight": bool(self.show_preflight_var.get()),
            "last_browse_dir": self._last_browse_dir,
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

    def _count_conversion_targets(
        self, source_path: Path, target_files: list[Path] | None
    ) -> int:
        if target_files is not None:
            return sum(1 for p in target_files if p.is_file())
        try:
            return len(find_source_files(source_path, self.logger))
        except Exception:
            self.logger.exception("Could not count source audio files")
            return 0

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

        found = self._count_conversion_targets(source_path, target_files)
        if found <= 0:
            messagebox.showinfo(
                "No Audio Files",
                "No .wav or .flac files were found in this location.",
                parent=self.root,
            )
            return
        fmt_label = self._current_format().label.split(" — ")[0]
        keep_flac = bool(self.keep_flac_var.get()) and fmt_label != "FLAC"
        delete_originals = bool(self.delete_wav_var.get())
        summary = build_preflight_summary(
            found, fmt_label, keep_flac, delete_originals
        )
        warning = None
        if delete_originals:
            warning = (
                f"This will permanently delete {found} original file(s) after "
                "the outputs are verified. This cannot be undone."
            )

        def _launch() -> None:
            self._launch_conversion_thread(options, target_files=target_files)

        if self.show_preflight_var.get():
            existing = getattr(self, "_preflight_dialog", None)
            if existing is not None:
                try:
                    still_open = bool(existing.winfo_exists())
                except tk.TclError:
                    still_open = False
                if still_open:
                    existing.lift()
                    existing.focus_set()
                    return
            self._preflight_dialog = PreflightDialog(
                self.root, summary, warning, _launch
            )
            return
        if delete_originals and self.confirm_delete_var.get() and not messagebox.askyesno(
            "Delete Original Files?",
            f"{warning}\n\n{summary}\n\nStart converting?",
            parent=self.root,
        ):
            return
        _launch()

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
        self._failed_records.clear()
        self._failed_keys.clear()
        self._last_stats = {}
        self.failure_var.set("")
        with contextlib.suppress(Exception):
            self.show_errors_btn.configure(state=tk.DISABLED)
        self._set_busy(True, "Preparing conversion…")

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

    def _record_failure(self, rec: dict[str, object]) -> None:
        status = str(rec.get("status") or "").lower()
        if status not in ("failed", "missing"):
            return
        wav_path = str(rec.get("wav_path") or "")
        key = wav_path or str(rec.get("rel_key") or "")
        if key in self._failed_keys:
            return
        self._failed_keys.add(key)
        name = str(rec.get("rel_key") or "")
        if not name and wav_path:
            name = Path(wav_path).name
        error = str(rec.get("last_error") or "")
        if not error:
            error = "File could not be converted." if status == "failed" else "File is missing."
        self._failed_records.append({"name": name or "(unknown file)", "error": error})
        count = len(self._failed_records)
        self.failure_var.set(f"{count} need attention")
        with contextlib.suppress(Exception):
            self.show_errors_btn.configure(state=tk.NORMAL)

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
                total = int(msg[1]) if len(msg) > 1 else 0
                self._current_index = 0
                self._current_total = total
                if total:
                    self.progress_line_var.set(f"Starting — {total} file(s) to process")
                else:
                    self.progress_line_var.set("Starting…")
            elif kind == "scan_progress":
                self._update_progress_display(float(msg[1]))
            elif kind == "encode_progress":
                overall, _completed, s = msg[1], msg[2], msg[3]
                self._update_progress_display(float(overall))
                self.summary_var.set(format_stats_sentence(s))
            elif kind == "current":
                if not self.cancel_event.is_set():
                    if len(msg) >= 4 and isinstance(msg[1], int):
                        self._current_index = int(msg[1])
                        self._current_total = int(msg[2])
                        name = str(msg[3])
                        self.progress_line_var.set(
                            f"File {self._current_index} of {self._current_total} — {name}"
                        )
                    else:
                        text = str(msg[1])
                        self.progress_line_var.set(text)
                    self.current_file_var.set(self.progress_line_var.get())
            elif kind == "stats":
                s = msg[1]
                self.summary_var.set(format_stats_sentence(s))
            elif kind == "progress":
                _step, fraction, s, rec = msg[1], msg[2], msg[3], msg[4]
                self._update_progress_display(float(fraction))
                self.summary_var.set(format_stats_sentence(s))
                if rec is not None:
                    self._record_failure(rec)
                    self._apply_row_update(rec)
            elif kind == "scan_done":
                summary = msg[1]
                self.progress_bar.stop()
                self.progress_eta_var.set("")
                if self.cancel_event.is_set():
                    status = f"Scan cancelled ({summary['indexed']} indexed)"
                else:
                    self._update_progress_display(1.0)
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
                self._last_stats = dict(s)
                self.summary_var.set(format_stats_sentence(s))
                self.progress_eta_var.set("")
                if self.cancel_event.is_set():
                    status = "Cancelled"
                elif s["found"] == 0:
                    status = "No audio files found"
                else:
                    self._update_progress_display(1.0)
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
    more than one process) is left alone. This complements the console-free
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
