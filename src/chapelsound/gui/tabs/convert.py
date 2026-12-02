"""Main Tkinter application window for ChapelSound LectureConverter."""

from __future__ import annotations

import contextlib
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from chapelsound.config import (
    CHANNEL_CHOICES,
    CHANNEL_TO_LABEL,
    DEFAULT_OUTPUT_FORMAT,
    DEFAULT_WORKERS,
    FFMPEG_PRESETS,
    OUTPUT_FORMAT_BY_LABEL,
    OUTPUT_FORMATS,
    PRESET_BY_ID,
    PRESET_ID_BY_LABEL,
    QUALITY_DISPLAY_LABELS,
    SAMPLE_RATE_CHOICES,
    SAMPLE_RATE_TO_LABEL,
    get_output_format,
)
from chapelsound.ffmpeg_runner import find_ffmpeg_executable
from chapelsound.fs_utils import (
    SOURCE_AUDIO_SUFFIXES,
    build_preflight_summary,
    common_source_root,
    find_source_files,
    normalize_path,
)
from chapelsound.gui.dialogs import (
    CompletionDialog,
    FFmpegHelpDialog,
    NamingDialog,
    ShowErrorsDialog,
    TranscriptionDialog,
)
from chapelsound.gui.metadata_dialog import (
    MetadataEditorDialog,
)
from chapelsound.gui.tooltip import add_tooltip
from chapelsound.models import (
    AudioMetadata,
    OutputFormat,
    TranscriptionOptions,
)


class ConvertTabMixin:
    def _build_convert_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        self._main_canvas = tk.Canvas(
            parent,
            highlightthickness=0,
            borderwidth=0,
        )
        self._main_vsb = ttk.Scrollbar(
            parent, orient=tk.VERTICAL, command=self._main_canvas.yview
        )
        self._main_canvas.configure(yscrollcommand=self._main_vsb.set)
        self._main_canvas.grid(row=0, column=0, sticky="nsew")
        self._main_vsb.grid(row=0, column=1, sticky="ns")

        self.main_frame = ttk.Frame(self._main_canvas, padding=4)
        self.main_frame.columnconfigure(0, weight=1)
        self._main_window_id = self._main_canvas.create_window(
            (0, 0), window=self.main_frame, anchor="nw"
        )
        self.main_frame.bind("<Configure>", self._on_main_frame_configure)
        self._main_canvas.bind("<Configure>", self._on_main_canvas_configure)

        self._build_convert_content(self.main_frame)
        self._bind_main_mousewheel()

    def _initialise_convert_controls(self) -> None:
        """Refresh the converter widgets after they have been built."""
        self._refresh_set_selector()
        self._apply_mode_visibility(initial=True)
        initial_format = self._current_format()
        self.format_description_var.set(initial_format.description)
        self._update_quality_controls()
        self._update_workers_label()
        self._update_ffmpeg_preview()
        self._update_naming_preview()
        self._update_preflight_summary()
        self._update_start_button_state()

    def _build_convert_content(self, frame: ttk.Frame) -> None:
        header = ttk.Frame(frame)
        header.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(header, text="Convert audio").pack(
            side=tk.LEFT
        )
        self.adv_chk = ttk.Checkbutton(
            header,
            text="Advanced settings",
            variable=self.advanced_mode_var,
            command=self._on_toggle_advanced_mode,
        )
        self.adv_chk.pack(side=tk.RIGHT, padx=(0, 12))

        self.paths_frame = ttk.LabelFrame(
            frame, text="Source & output", padding=12
        )
        self.paths_frame.pack(fill=tk.X)
        self.paths_frame.columnconfigure(1, weight=1)

        self.src_label = ttk.Label(self.paths_frame, text="Source audio:")
        self.src_label.grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.src_entry = ttk.Entry(
            self.paths_frame, textvariable=self.source_path_var
        )
        self.src_entry.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self.choose_source_btn = ttk.Menubutton(
            self.paths_frame, text="Choose…"
        )
        source_menu = tk.Menu(self.choose_source_btn, tearoff=False)
        source_menu.add_command(
            label="Choose audio file(s)…", command=self._browse_source_files
        )
        source_menu.add_command(
            label="Choose folder…", command=self._browse_source_dir
        )
        self.choose_source_btn.configure(menu=source_menu)
        self.choose_source_btn.grid(row=0, column=2, sticky="w", padx=(0, 6))

        self.open_source_btn = ttk.Button(
            self.paths_frame,
            text="Open source folder",
            command=self._open_source_folder,
        )
        self.open_source_btn.grid(row=0, column=3, sticky="w")

        ttk.Label(self.paths_frame, text="Output folder:").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=(10, 0)
        )
        self.out_entry = ttk.Entry(
            self.paths_frame, textvariable=self.output_dir_var
        )
        self.out_entry.grid(
            row=1, column=1, sticky="ew", padx=(0, 8), pady=(10, 0)
        )
        self.out_browse_btn = ttk.Button(
            self.paths_frame, text="Choose…", command=self._browse_output_dir
        )
        self.out_browse_btn.grid(row=1, column=2, sticky="w", pady=(10, 0))
        self.out_clear_btn = ttk.Button(
            self.paths_frame,
            text="Same as source",
            command=self._clear_output_dir,
        )
        self.out_clear_btn.grid(
            row=1, column=3, sticky="w", padx=(6, 0), pady=(10, 0)
        )

        self.cloud_chk = ttk.Checkbutton(
            self.paths_frame,
            text="Download OneDrive cloud-only files automatically",
            variable=self.allow_cloud_var,
            command=self._schedule_persist_settings,
        )
        self.cloud_chk.grid(
            row=2, column=0, columnspan=4, sticky="w", pady=(10, 0)
        )

        self.action_row = ttk.Frame(frame)
        self.action_row.pack(fill=tk.X, pady=(14, 0))
        self.start_btn = ttk.Button(
            self.action_row,
            text="Start",
            command=self.start_conversion,
        )
        self.start_btn.pack(side=tk.LEFT)
        self.cancel_btn = ttk.Button(
            self.action_row,
            text="Cancel",
            command=self.cancel_job,
            state=tk.DISABLED,
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.open_output_btn = ttk.Button(
            self.action_row,
            text="Open output folder",
            command=self._open_last_output,
            state=tk.DISABLED,
        )
        self.open_output_btn.pack(side=tk.RIGHT)

        safety_row = ttk.Frame(frame)
        safety_row.pack(fill=tk.X, pady=(10, 0))
        self.delete_wav_chk = ttk.Checkbutton(
            safety_row,
            text="⚠ Delete original WAV files when done",
            variable=self.delete_wav_var,
            command=self._on_delete_changed,
        )
        self.delete_wav_chk.pack(side=tk.LEFT)
        ttk.Label(
            safety_row,
            text="Only removes a source after its outputs verify.",
        ).pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(
            frame,
            textvariable=self.preflight_var,
            wraplength=760,
        ).pack(fill=tk.X, pady=(8, 0))

        self.prog_frame = ttk.LabelFrame(frame, text="Progress", padding=12)
        self.prog_frame.pack(fill=tk.X, pady=(10, 0))
        self.prog_frame.columnconfigure(0, weight=1)

        self.progress_bar = ttk.Progressbar(
            self.prog_frame, mode="determinate", maximum=100, value=0
        )
        self.progress_bar.grid(row=0, column=0, columnspan=4, sticky="ew")

        self.progress_label = ttk.Label(
            self.prog_frame,
            textvariable=self.progress_line_var,
            anchor=tk.W,
        )
        self.progress_label.grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Label(
            self.prog_frame,
            textvariable=self.progress_percent_var,
            width=7,
            anchor=tk.E,
        ).grid(row=1, column=3, sticky="e", pady=(8, 0))

        ttk.Label(
            self.prog_frame, textvariable=self.summary_var, anchor=tk.W
        ).grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.failure_label = ttk.Label(
            self.prog_frame,
            textvariable=self.failure_var,
        )
        self.failure_label.grid(row=2, column=1, sticky="w", padx=(12, 6))
        self.show_errors_btn = ttk.Button(
            self.prog_frame,
            text="Show errors",
            command=self._show_failures,
            state=tk.DISABLED,
        )
        self.show_errors_btn.grid(row=2, column=2, sticky="w")
        ttk.Label(
            self.prog_frame, textvariable=self.progress_eta_var, anchor=tk.E
        ).grid(row=2, column=3, sticky="e")

        options_row = ttk.Frame(self.prog_frame)
        options_row.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        self.show_popup_chk = ttk.Checkbutton(
            options_row,
            text="Show completion pop-up",
            variable=self.show_completion_popup_var,
            command=self._persist_settings,
        )
        self.show_popup_chk.pack(side=tk.LEFT)
        ttk.Button(
            options_row,
            text="Show details",
            command=lambda: self._select_tab("log"),
        ).pack(side=tk.RIGHT)

        self.adv_settings_frame = ttk.Frame(frame)
        self.adv_settings_frame.columnconfigure(0, weight=1)
        self._build_advanced_settings(self.adv_settings_frame)

        mode = self.target_mode_var.get()
        labels = {
            "file": "Source audio:",
            "files": "Source files:",
            "folder": "Source folder:",
        }
        self.src_label.configure(text=labels.get(mode, "Source audio:"))
        if mode == "files" and self.selected_wav_files:
            self.source_path_var.set(self._selected_files_summary())

    def _build_advanced_settings(self, parent: ttk.Frame) -> None:
        preset_card = ttk.LabelFrame(
            parent, text="Preset, format & speed", padding=12
        )
        preset_card.pack(fill=tk.X, pady=(10, 0))
        preset_card.columnconfigure(1, weight=1)
        preset_card.columnconfigure(3, weight=1)

        ttk.Label(preset_card, text="Preset:").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.preset_combo = ttk.Combobox(
            preset_card,
            textvariable=self.preset_label_var,
            values=[p.label for p in FFMPEG_PRESETS],
            width=34,
            state="readonly",
        )
        self.preset_combo.grid(row=0, column=1, columnspan=3, sticky="w")
        self.preset_combo.bind("<<ComboboxSelected>>", self._on_preset_selected)

        ttk.Label(
            preset_card, textvariable=self.preset_desc_var
        ).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(4, 8)
        )

        ttk.Label(preset_card, text="Output format:").grid(
            row=2, column=0, sticky="w", padx=(0, 8)
        )
        self.format_combo = ttk.Combobox(
            preset_card,
            textvariable=self.output_format_var,
            values=[f.label for f in OUTPUT_FORMATS],
            width=34,
            state="readonly",
        )
        self.format_combo.grid(row=2, column=1, columnspan=3, sticky="w")
        self.format_combo.bind("<<ComboboxSelected>>", self._on_format_selected)
        ttk.Label(
            preset_card,
            textvariable=self.format_description_var,
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 8))

        self.quality_label = ttk.Label(preset_card, text="Quality:")
        self.quality_label.grid(row=4, column=0, sticky="w", padx=(0, 8))
        self.quality_combo = ttk.Combobox(
            preset_card,
            textvariable=self.quality_display_var,
            width=24,
            state="readonly",
        )
        self.quality_combo.grid(row=4, column=1, sticky="w")
        self.quality_combo.bind(
            "<<ComboboxSelected>>", self._on_quality_display_selected
        )

        ttk.Label(preset_card, text="Channels:").grid(
            row=4, column=2, sticky="w", padx=(16, 8)
        )
        self.channels_combo = ttk.Combobox(
            preset_card,
            textvariable=self.channels_label_var,
            values=list(CHANNEL_CHOICES.keys()),
            width=14,
            state="readonly",
        )
        self.channels_combo.grid(row=4, column=3, sticky="w")
        self.channels_combo.bind(
            "<<ComboboxSelected>>", self._on_manual_encoding_change
        )

        ttk.Label(preset_card, text="Sample rate:").grid(
            row=5, column=0, sticky="w", padx=(0, 8), pady=(8, 0)
        )
        self.sample_rate_combo = ttk.Combobox(
            preset_card,
            textvariable=self.sample_rate_label_var,
            values=list(SAMPLE_RATE_CHOICES.keys()),
            width=12,
            state="readonly",
        )
        self.sample_rate_combo.grid(row=5, column=1, sticky="w", pady=(8, 0))
        self.sample_rate_combo.bind(
            "<<ComboboxSelected>>", self._on_manual_encoding_change
        )

        ttk.Label(
            preset_card, textvariable=self.workers_label_var
        ).grid(row=5, column=2, sticky="w", padx=(16, 8), pady=(8, 0))
        self.workers_spin = ttk.Spinbox(
            preset_card,
            from_=1,
            to=16,
            textvariable=self.workers_var,
            width=5,
            state="readonly",
            command=self._schedule_persist_settings,
        )
        self.workers_spin.grid(row=5, column=3, sticky="w", pady=(8, 0))
        self.workers_spin.bind("<KeyRelease>", lambda _e: self._schedule_persist_settings())
        self.workers_spin.bind("<FocusOut>", lambda _e: self._schedule_persist_settings())
        self.workers_var.trace_add("write", lambda *_a: self._update_workers_label())

        self.force_chk = ttk.Checkbutton(
            preset_card,
            text="Force re-convert",
            variable=self.force_reconvert_var,
            command=self._schedule_persist_settings,
        )
        self.force_chk.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.left_only_chk = ttk.Checkbutton(
            preset_card,
            text="Left channel only",
            variable=self.left_channel_only_var,
            command=self._on_manual_encoding_change,
        )
        self.left_only_chk.grid(
            row=6, column=2, columnspan=2, sticky="w", pady=(8, 0)
        )

        archive_card = ttk.LabelFrame(
            parent, text="Archive & safety", padding=12
        )
        archive_card.pack(fill=tk.X, pady=(10, 0))
        archive_card.columnconfigure(1, weight=1)
        archive_card.columnconfigure(3, weight=1)

        self.keep_flac_chk = ttk.Checkbutton(
            archive_card,
            text="Keep lossless FLAC archive",
            variable=self.keep_flac_var,
            command=self._on_keep_flac_changed,
        )
        self.keep_flac_chk.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(archive_card, text="FLAC level:").grid(
            row=0, column=2, sticky="w", padx=(16, 8)
        )
        self.flac_level_spin = ttk.Spinbox(
            archive_card,
            from_=0,
            to=12,
            width=5,
            textvariable=self.flac_compression_var,
            command=self._schedule_persist_settings,
        )
        self.flac_level_spin.grid(row=0, column=3, sticky="w")

        self.archive_filters_chk = ttk.Checkbutton(
            archive_card,
            text="Apply speech filters to FLAC too",
            variable=self.archive_filters_var,
            command=self._schedule_persist_settings,
        )
        self.archive_filters_chk.grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(10, 0)
        )

        ttk.Label(archive_card, text="FFmpeg -af filter:").grid(
            row=2, column=0, sticky="w", padx=(0, 8), pady=(10, 0)
        )
        self.af_entry = ttk.Entry(
            archive_card, textvariable=self.audio_filter_var
        )
        self.af_entry.grid(
            row=2, column=1, columnspan=3, sticky="ew", pady=(10, 0)
        )
        self.af_entry.bind("<KeyRelease>", self._on_manual_encoding_change)
        ttk.Label(
            archive_card, textvariable=self.ffmpeg_preview_var
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Button(
            archive_card,
            text="What do these mean?",
            command=self._show_ffmpeg_help,
        ).grid(row=3, column=3, sticky="e", pady=(4, 0))

        meta_card = ttk.LabelFrame(
            parent, text="Metadata & transcription (optional)", padding=12
        )
        meta_card.pack(fill=tk.X, pady=(10, 0))
        meta_card.columnconfigure(1, weight=1)

        self.embed_meta_chk = ttk.Checkbutton(
            meta_card,
            text="Embed MP3 tags on convert",
            variable=self.embed_metadata_var,
            command=self._on_metadata_toggle,
        )
        self.embed_meta_chk.grid(row=0, column=0, sticky="w")
        self.transcribe_chk = ttk.Checkbutton(
            meta_card,
            text="Transcribe after convert",
            variable=self.transcribe_enabled_var,
            command=self._on_transcription_toggle,
        )
        self.transcribe_chk.grid(row=0, column=1, sticky="w", padx=(16, 0))

        self.metadata_detail_frame = ttk.Frame(meta_card)
        self.metadata_detail_frame.grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        self.metadata_detail_frame.columnconfigure(1, weight=1)
        ttk.Label(self.metadata_detail_frame, text="Set / Album:").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.active_set_combo = ttk.Combobox(
            self.metadata_detail_frame,
            textvariable=self.active_set_label_var,
            width=26,
            state="readonly",
        )
        self.active_set_combo.grid(row=0, column=1, sticky="w")
        self.active_set_combo.bind(
            "<<ComboboxSelected>>", self._on_active_set_changed
        )
        self.auto_track_chk = ttk.Checkbutton(
            self.metadata_detail_frame,
            text="Auto track # (1/N…)",
            variable=self.metadata_auto_track_var,
            command=self._schedule_persist_settings,
        )
        self.auto_track_chk.grid(row=0, column=2, sticky="w", padx=(12, 0))
        self.edit_tags_btn = ttk.Button(
            self.metadata_detail_frame,
            text="Edit MP3 Tags & Sets…",
            command=self._open_metadata_editor,
        )
        self.edit_tags_btn.grid(row=0, column=3, sticky="w", padx=(12, 0))
        self.transcribe_cfg_btn = ttk.Button(
            self.metadata_detail_frame,
            text="Transcription settings…",
            command=self._open_transcription_settings,
        )
        self.transcribe_cfg_btn.grid(row=1, column=3, sticky="e", pady=(6, 0))

        naming_card = ttk.LabelFrame(
            parent, text="Output file names", padding=12
        )
        naming_card.pack(fill=tk.X, pady=(10, 0))
        naming_card.columnconfigure(1, weight=1)

        ttk.Radiobutton(
            naming_card,
            text="Same as source (sermon.wav → sermon.mp3)",
            value="source",
            variable=self.naming_mode_var,
            command=self._on_naming_changed,
        ).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            naming_card,
            text="Custom pattern",
            value="custom",
            variable=self.naming_mode_var,
            command=self._on_naming_changed,
        ).grid(row=0, column=1, sticky="w", padx=(16, 0))

        self.naming_custom_frame = ttk.Frame(naming_card)
        self.naming_custom_frame.grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        self.naming_custom_frame.columnconfigure(1, weight=1)
        ttk.Label(self.naming_custom_frame, text="Pattern:").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.naming_pattern_entry = ttk.Entry(
            self.naming_custom_frame, textvariable=self.naming_pattern_var
        )
        self.naming_pattern_entry.grid(row=0, column=1, sticky="ew")
        self.naming_pattern_entry.bind("<KeyRelease>", self._on_naming_changed)
        num_row = ttk.Frame(self.naming_custom_frame)
        num_row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Label(num_row, text="Start at:").pack(side=tk.LEFT)
        self.naming_start_spin = ttk.Spinbox(
            num_row,
            from_=0,
            to=999999,
            textvariable=self.naming_start_var,
            width=8,
            command=self._on_naming_changed,
        )
        self.naming_start_spin.pack(side=tk.LEFT, padx=(4, 14))
        ttk.Label(num_row, text="Step:").pack(side=tk.LEFT)
        self.naming_step_spin = ttk.Spinbox(
            num_row,
            from_=1,
            to=10000,
            textvariable=self.naming_step_var,
            width=6,
            command=self._on_naming_changed,
        )
        self.naming_step_spin.pack(side=tk.LEFT, padx=(4, 14))
        ttk.Label(num_row, text="Digits:").pack(side=tk.LEFT)
        self.naming_digits_spin = ttk.Spinbox(
            num_row,
            from_=1,
            to=8,
            textvariable=self.naming_digits_var,
            width=4,
            command=self._on_naming_changed,
        )
        self.naming_digits_spin.pack(side=tk.LEFT, padx=(4, 0))
        for spin in (
            self.naming_start_spin,
            self.naming_step_spin,
            self.naming_digits_spin,
        ):
            spin.bind("<KeyRelease>", self._on_naming_changed)
            spin.bind("<FocusOut>", self._on_naming_changed)

        preview_row = ttk.Frame(naming_card)
        preview_row.grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        preview_row.columnconfigure(1, weight=1)
        ttk.Label(preview_row, text="Preview:").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.naming_preview_entry = ttk.Entry(
            preview_row,
            textvariable=self.naming_preview_var,
            state="readonly",
        )
        self.naming_preview_entry.grid(row=0, column=1, sticky="ew")
        self.naming_note_label = ttk.Label(
            naming_card,
            textvariable=self.naming_note_var,
        )
        self.naming_note_label.grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        self._attach_convert_tooltips()
        self._update_naming_visibility()
        self._update_optional_visibility()

    def _attach_convert_tooltips(self) -> None:
        hints = (
            (self.src_entry, "Path to one audio file, several files, or a folder."),
            (self.choose_source_btn, "Choose audio files or a folder."),
            (self.open_source_btn, "Open the folder that contains the source audio."),
            (self.start_btn, "Start converting (Ctrl+Enter)."),
            (self.cancel_btn, "Cancel the running job."),
            (self.open_output_btn, "Open the folder that received the last output."),
            (self.workers_spin, "How many CPU cores to use for parallel conversion."),
            (self.force_chk, "Re-encode files even if a valid output already exists."),
            (self.keep_flac_chk, "Keep a verified lossless FLAC master next to each output."),
            (self.flac_level_spin, "FLAC compression level (0 fastest, 5 default, 12 smallest)."),
            (self.delete_wav_chk, "Delete the source WAV only after both outputs verify."),
            (self.af_entry, "Optional FFmpeg audio filter for speech cleanup."),
            (self.quality_combo, "Encoder quality: better quality creates larger files."),
            (self.channels_combo, "Mono is smaller for one speaker; stereo keeps the original image."),
            (self.sample_rate_combo, "Preserve the source rate unless you have a reason to resample."),
            (self.preset_combo, "Ready-made encoder settings."),
        )
        for widget, text in hints:
            add_tooltip(widget, text)

    def _on_main_frame_configure(self, _event: tk.Event | None = None) -> None:
        self._sync_main_window_size()

    def _on_main_canvas_configure(self, _event: tk.Event) -> None:
        self._sync_main_window_size()

    def _sync_main_window_size(self) -> None:
        canvas = getattr(self, "_main_canvas", None)
        main_frame = getattr(self, "main_frame", None)
        if canvas is None or main_frame is None:
            return
        try:
            if not canvas.winfo_exists() or not main_frame.winfo_exists():
                return
            width = max(1, canvas.winfo_width())
            available_h = max(1, canvas.winfo_height())
            needed_h = max(1, main_frame.winfo_reqheight())
            height = max(available_h, needed_h)
            if (width, height) != getattr(self, "_main_item_size", None):
                self._main_item_size = (width, height)
                canvas.itemconfigure(
                    self._main_window_id, width=width, height=height
                )
            canvas.configure(scrollregion=(0, 0, width, height))
        except tk.TclError:
            return

    def _update_main_scrollbar(self) -> None:
        # The scrollbar is always present in the tab layout.
        return

    def _bind_main_mousewheel(self) -> None:
        def walk(widget: tk.Misc) -> None:
            widget.bind("<MouseWheel>", self._on_main_mousewheel, add="+")
            widget.bind("<Button-4>", self._on_main_mousewheel, add="+")
            widget.bind("<Button-5>", self._on_main_mousewheel, add="+")
            for child in widget.winfo_children():
                walk(child)

        walk(self.main_frame)

    def _on_main_mousewheel(self, event: tk.Event) -> None:
        needed = self.main_frame.winfo_reqheight()
        available = self._main_canvas.winfo_height()
        if needed <= available + 1:
            return
        try:
            widget_class = event.widget.winfo_class()
        except tk.TclError:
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

    def _apply_mode_visibility(self, initial: bool = False) -> None:
        if self.advanced_mode_var.get():
            self.adv_settings_frame.pack(fill=tk.X)
        else:
            self.adv_settings_frame.pack_forget()
        if not initial:
            self.root.after_idle(self._sync_main_window_size)
            self._schedule_persist_settings()

    def _on_toggle_advanced_mode(self) -> None:
        self._apply_mode_visibility(initial=False)
        self._update_quality_controls()
        self._update_ffmpeg_preview()
        self._update_naming_preview()
        self._update_preflight_summary()
        self._persist_settings()

    def _on_target_mode_changed(self) -> None:
        mode = self.target_mode_var.get()
        labels = {
            "file": "Source audio:",
            "files": "Source files:",
            "folder": "Source folder:",
        }
        self.src_label.configure(text=labels.get(mode, "Source audio:"))
        if mode == "files" and self.selected_wav_files:
            self.source_path_var.set(self._selected_files_summary())
        self._update_start_button_state()
        self._schedule_preflight_update()
        self._persist_settings()

    def _selected_files_summary(self) -> str:
        count = len(self.selected_wav_files)
        if count == 0:
            return ""
        if count == 1:
            return str(self.selected_wav_files[0])
        return f"{count} source files selected"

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

        self._update_quality_controls()
        self._update_ffmpeg_preview()
        self._update_preflight_summary()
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
        self._update_quality_controls()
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
        self.quality_var.set(fmt.default_quality)
        self._update_quality_controls()
        self._update_ffmpeg_preview()
        self._update_naming_preview()
        self._update_preflight_summary()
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
        self._update_naming_visibility()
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
        self._update_quality_controls()
        self._update_ffmpeg_preview()
        self._update_preflight_summary()
        self._persist_settings()

    def _update_quality_controls(self) -> None:
        fmt = self._current_format()
        labels = QUALITY_DISPLAY_LABELS.get(fmt.format_id, {})
        options: list[str] = []
        self._quality_display_to_value = {}
        for quality in fmt.quality_choices:
            label = labels.get(str(quality), str(quality))
            display = f"{label} ({quality})"
            options.append(display)
            self._quality_display_to_value[display] = str(quality)
        if self.quality_var.get() not in fmt.quality_choices:
            self.quality_var.set(fmt.default_quality)
        current = str(self.quality_var.get())
        for display, value in self._quality_display_to_value.items():
            if value == current:
                self.quality_display_var.set(display)
                break
        with contextlib.suppress(tk.TclError):
            self.quality_label.configure(text=f"{fmt.quality_label}:")
            self.quality_combo.configure(values=options)

    def _on_quality_display_selected(
        self, _event: tk.Event | None = None
    ) -> None:
        value = getattr(self, "_quality_display_to_value", {}).get(
            self.quality_display_var.get()
        )
        if value is not None:
            self.quality_var.set(value)
        self._on_manual_encoding_change()

    def _update_workers_label(self) -> None:
        try:
            workers = max(1, min(16, int(self.workers_var.get())))
        except (tk.TclError, ValueError):
            workers = DEFAULT_WORKERS
        noun = "core" if workers == 1 else "cores"
        self.workers_label_var.set(f"CPU {noun} to use:")

    def _on_source_path_changed(self) -> None:
        self._update_start_button_state()
        self._update_naming_preview()
        self._schedule_preflight_update()
        self._schedule_persist_settings()

    def _schedule_preflight_update(self) -> None:
        if self._preflight_after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._preflight_after_id)
        self._preflight_after_id = self.root.after(
            250, self._update_preflight_summary
        )

    def _preflight_count(self) -> int:
        mode = self.target_mode_var.get()
        raw = self.source_path_var.get().strip()
        selected_key = tuple(str(p) for p in self.selected_wav_files)
        stamp = 0
        path = normalize_path(raw) if raw else None
        if path is not None:
            try:
                stamp = path.stat().st_mtime_ns
            except OSError:
                stamp = 0
        cache_key = (mode, raw, selected_key, stamp)
        if getattr(self, "_preflight_cache_key", None) == cache_key:
            return getattr(self, "_preflight_cache_count", 0)
        count = 0
        if mode == "files":
            count = sum(1 for p in self.selected_wav_files if p.is_file())
        elif path is not None:
            try:
                if path.is_file():
                    count = 1
                elif path.is_dir():
                    count = len(find_source_files(path, self.logger))
            except OSError:
                count = 0
        self._preflight_cache_key = cache_key
        self._preflight_cache_count = count
        return count

    def _update_preflight_summary(self) -> None:
        self._preflight_after_id = None
        raw = self.source_path_var.get().strip()
        if not raw or (
            self.target_mode_var.get() == "files" and not self.selected_wav_files
        ):
            self.preflight_var.set("Choose a source file or folder to begin.")
            return
        found = self._preflight_count()
        if found <= 0:
            self.preflight_var.set(
                "No audio files found in this location yet. "
                "Use .wav or .flac files."
            )
            return
        fmt_label = self._current_format().label.split(" — ")[0]
        keep_flac = bool(self.keep_flac_var.get()) and fmt_label != "FLAC"
        summary = build_preflight_summary(
            found, fmt_label, keep_flac, bool(self.delete_wav_var.get())
        )
        self.preflight_var.set(summary)

    def _on_keep_flac_changed(self) -> None:
        self.archive_filters_chk.configure(
            state=tk.NORMAL if self.keep_flac_var.get() else tk.DISABLED
        )
        self._update_preflight_summary()
        self._schedule_persist_settings()

    def _on_delete_changed(self) -> None:
        self._update_preflight_summary()
        self._schedule_persist_settings()

    def _on_metadata_toggle(self) -> None:
        state = tk.NORMAL if self.embed_metadata_var.get() else tk.DISABLED
        readonly = "readonly" if self.embed_metadata_var.get() else tk.DISABLED
        for widget in (self.auto_track_chk, self.edit_tags_btn):
            self._set_widget_state(widget, state)
        self._set_widget_state(self.active_set_combo, readonly)
        self._update_optional_visibility()
        self._schedule_persist_settings()

    def _on_transcription_toggle(self) -> None:
        self._set_widget_state(
            self.transcribe_cfg_btn,
            tk.NORMAL if self.transcribe_enabled_var.get() else tk.DISABLED,
        )
        self._update_optional_visibility()
        self._schedule_persist_settings()

    def _update_optional_visibility(self) -> None:
        show = bool(
            self.embed_metadata_var.get()
            or self.transcribe_enabled_var.get()
        )
        with contextlib.suppress(tk.TclError):
            if show:
                self.metadata_detail_frame.grid()
            else:
                self.metadata_detail_frame.grid_remove()

    def _update_naming_visibility(self) -> None:
        custom = self.naming_mode_var.get() == "custom"
        with contextlib.suppress(tk.TclError):
            if custom:
                self.naming_custom_frame.grid()
            else:
                self.naming_custom_frame.grid_remove()

    def _open_source_folder(self) -> None:
        mode = self.target_mode_var.get()
        target: Path | None = None
        if mode == "files":
            target = common_source_root(
                [p for p in self.selected_wav_files if p.is_file()]
            )
        else:
            raw = self.source_path_var.get().strip()
            path = normalize_path(raw) if raw else None
            if path is not None:
                target = path if path.is_dir() else path.parent
        if target is None or not target.is_dir():
            target = Path(self._default_browse_dir())
        self._open_folder(target)

    def _show_failures(self) -> None:
        ShowErrorsDialog(self.root, list(self._failed_records))

    @staticmethod
    def _set_widget_state(widget: tk.Widget, state: str) -> None:
        with contextlib.suppress(tk.TclError):
            widget.configure(state=state)

    def _set_convert_busy(self, busy: bool) -> None:
        normal_or_disabled = tk.DISABLED if busy else tk.NORMAL
        readonly_or_disabled = tk.DISABLED if busy else "readonly"

        for widget in (
            self.choose_source_btn,
            self.open_source_btn,
            self.out_browse_btn,
            self.out_clear_btn,
            self.edit_tags_btn,
            self.transcribe_cfg_btn,
        ):
            self._set_widget_state(widget, normal_or_disabled)
        for widget in (self.src_entry, self.out_entry, self.af_entry, self.naming_pattern_entry):
            self._set_widget_state(widget, normal_or_disabled)
        for widget in (
            self.adv_chk,
            self.cloud_chk,
            self.force_chk,
            self.left_only_chk,
            self.keep_flac_chk,
            self.delete_wav_chk,
            self.archive_filters_chk,
            self.embed_meta_chk,
            self.auto_track_chk,
            self.transcribe_chk,
            self.show_popup_chk,
        ):
            self._set_widget_state(widget, normal_or_disabled)
        for widget in (
            self.preset_combo,
            self.format_combo,
            self.quality_combo,
            self.channels_combo,
            self.sample_rate_combo,
            self.workers_spin,
            self.active_set_combo,
        ):
            self._set_widget_state(widget, readonly_or_disabled)
        for widget in (
            self.flac_level_spin,
            self.naming_start_spin,
            self.naming_step_spin,
            self.naming_digits_spin,
        ):
            self._set_widget_state(widget, normal_or_disabled)

    def _default_browse_dir(self) -> str:
        if self._last_browse_dir and Path(self._last_browse_dir).is_dir():
            return self._last_browse_dir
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

    def _remember_browse_dir(self, folder: str) -> None:
        if not folder:
            return
        path = normalize_path(folder)
        if path is None:
            return
        self._last_browse_dir = str(path if path.is_dir() else path.parent)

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
            self._remember_browse_dir(norm)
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
        self._remember_browse_dir(chosen[0])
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
            self._remember_browse_dir(norm)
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
            self._remember_browse_dir(norm)
            self.output_dir_var.set(norm)
            self._persist_settings()
            self.logger.info("Selected output folder: %s", norm)

    def _clear_output_dir(self) -> None:
        self.output_dir_var.set("")
        self._persist_settings()
        self.logger.info(
            "Output directory cleared; MP3s and FLACs will be written next to the sources."
        )

    def _update_progress_display(self, fraction: float) -> None:
        fraction = max(0.0, min(1.0, fraction))
        self._set_progress(value=fraction * 100)
        self.progress_percent_var.set(f"{round(fraction * 100)}%")
        self.progress_eta_var.set(self._format_eta(fraction))

    def _format_eta(self, fraction: float) -> str:
        if self._job_started_at is None or fraction <= 0.01 or fraction >= 0.999:
            return ""
        elapsed = time.monotonic() - self._job_started_at
        remaining = elapsed * (1.0 - fraction) / fraction
        if remaining < 1:
            return ""
        total_seconds = round(remaining)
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
        self._set_progress(value=0)
        self.progress_percent_var.set(
            "Stopped" if self.cancel_event.is_set() else "Done"
        )
        self.progress_eta_var.set("")
        self.progress_line_var.set(
            "Stopped" if self.cancel_event.is_set() else "Finished"
        )
        self.current_file_var.set(self.progress_line_var.get())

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
            self.root,
            title,
            message,
            out_dir,
            self._open_last_output,
            self._show_failures if self._failed_records else None,
        )
