"""Mutagen ID3v2.3 Metadata, Album Sets, Terms, Chapters & Transcript Editor."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import uuid

from chapelsound.config import (
    GENRE_SUGGESTIONS,
    LANGUAGE_SUGGESTIONS,
    LECTURE_HOUR_SUGGESTIONS,
    TERM_SUGGESTIONS,
)
from chapelsound.db import LectureIndexDB
from chapelsound.fs_utils import natural_sort_key
from chapelsound.gui.dialogs import TranscriptionDialog
from chapelsound.metadata import (
    apply_metadata_to_file_and_sync_db,
    datetime_from_file_mtime,
    export_transcript_to_srt,
    format_chapters_text,
    parse_chapters_text,
    parse_srt_to_text_and_segments,
    read_audio_metadata,
)
from chapelsound.models import AlbumSet, AudioMetadata, TranscriptionOptions
from chapelsound.transcriber import transcribe_and_embed


SUPPORTED_TAG_EXTENSIONS = (".mp3", ".m4a", ".ogg", ".opus", ".flac")


class MetadataEditorDialog(tk.Toplevel):
    """Unified editor for Album Sets/Terms, single-track tags, and batch MP3 tagging."""

    def __init__(
        self,
        parent: tk.Tk,
        db: LectureIndexDB,
        logger: logging.Logger,
        initial_files: list[Path] | None = None,
        initial_set_id: str = "",
        initial_transcription_opts: TranscriptionOptions | None = None,
        ffmpeg_exe: str = "ffmpeg",
        on_saved: Callable[[], None] | None = None,
        on_use_template: Callable[[AudioMetadata, str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Edit MP3 Metadata, Lecture Sets & Terms")
        self.geometry("1120x740")
        self.minsize(920, 620)
        self.transient(parent)

        self.db = db
        self.logger = logger
        self.ffmpeg_exe = ffmpeg_exe
        self.on_saved = on_saved
        self.on_use_template = on_use_template
        self._transcription_opts = initial_transcription_opts or TranscriptionOptions()

        self._tracks: list[Path] = []
        self._loaded_synced_lyrics: list[tuple[str, int]] = []
        self._sets_by_id: dict[str, AlbumSet] = {}
        self._active_set_id: str = initial_set_id
        self._batch_mode = False
        self._batch_vars: dict[str, tk.BooleanVar] = {}
        self._batch_checks: list[ttk.Checkbutton] = []

        self._init_vars()
        self._build_ui()
        self._reload_sets(select_set_id=initial_set_id)

        if initial_files:
            self._add_paths(initial_files)
        if self._tracks:
            self.track_listbox.selection_set(0)
            self._on_track_selection_changed()

    def _init_vars(self) -> None:
        # Set / Album vars
        self.set_choice_var = tk.StringVar(value="")
        self.set_name_var = tk.StringVar()
        self.set_term_var = tk.StringVar()
        self.set_mirror_term_var = tk.BooleanVar(value=True)
        self.set_series_var = tk.StringVar()
        self.set_album_artist_var = tk.StringVar()
        self.set_speaker_var = tk.StringVar()
        self.set_datetime_var = tk.StringVar()
        self.set_genre_var = tk.StringVar(value="Lecture")
        self.set_publisher_var = tk.StringVar()
        self.set_language_var = tk.StringVar()
        self.set_cover_var = tk.StringVar()
        self.set_comment_var = tk.StringVar()
        self.set_podcast_var = tk.BooleanVar(value=False)

        # Track vars
        self.title_var = tk.StringVar()
        self.speaker_var = tk.StringVar()
        self.co_speaker_var = tk.StringVar()
        self.album_var = tk.StringVar()
        self.term_var = tk.StringVar()
        self.mirror_term_var = tk.BooleanVar(value=True)
        self.series_var = tk.StringVar()
        self.album_artist_var = tk.StringVar()
        self.datetime_var = tk.StringVar()
        self.lecture_hour_var = tk.StringVar()
        self.genre_var = tk.StringVar()
        self.track_num_var = tk.StringVar()
        self.disc_num_var = tk.StringVar()
        self.publisher_var = tk.StringVar()
        self.copyright_var = tk.StringVar()
        self.language_var = tk.StringVar()
        self.comment_var = tk.StringVar()
        self.cover_path_var = tk.StringVar()
        self.cover_info_var = tk.StringVar(value="(None)")
        self.podcast_var = tk.BooleanVar(value=False)
        self.podcast_cat_var = tk.StringVar()
        self.podcast_desc_var = tk.StringVar()
        self.source_sha_var = tk.StringVar()

        self.custom_key_var = tk.StringVar()
        self.custom_val_var = tk.StringVar()
        self.mode_banner_var = tk.StringVar(
            value="Add or select a track on the left to inspect & edit its tags."
        )

        for field_name in (
            "title",
            "speaker",
            "co_speaker",
            "album",
            "term",
            "mirror_term_to_group",
            "series",
            "album_artist",
            "datetime_str",
            "lecture_hour",
            "genre",
            "track_number",
            "disc_number",
            "publisher",
            "copyright_text",
            "language",
            "comment",
            "cover_art_path",
            "podcast_mode",
            "chapters",
            "transcript",
            "custom_tags",
        ):
            self._batch_vars[field_name] = tk.BooleanVar(value=False)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        paned = ttk.PanedWindow(outer, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # --- Left Pane: Track List + Quick Sets Selector ---
        left = ttk.Frame(paned, padding=(0, 0, 8, 0))
        paned.add(left, weight=1)

        sets_box = ttk.LabelFrame(left, text="Lecture Sets / Albums", padding=8)
        sets_box.pack(fill=tk.X, pady=(0, 8))

        set_sel_row = ttk.Frame(sets_box)
        set_sel_row.pack(fill=tk.X)
        self.set_combo = ttk.Combobox(
            set_sel_row, textvariable=self.set_choice_var, state="readonly"
        )
        self.set_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.set_combo.bind("<<ComboboxSelected>>", self._on_set_combo_selected)
        ttk.Button(
            set_sel_row, text="Apply Set → Tracks", command=self._apply_active_set_to_tracks
        ).pack(side=tk.LEFT)

        tracks_box = ttk.LabelFrame(left, text="Audio Tracks", padding=8)
        tracks_box.pack(fill=tk.BOTH, expand=True)

        tb1 = ttk.Frame(tracks_box)
        tb1.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(tb1, text="Add Files…", command=self._browse_add_files).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(tb1, text="Add Folder…", command=self._browse_add_folder).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(tb1, text="Remove", command=self._remove_selected_tracks).pack(
            side=tk.LEFT
        )

        list_frame = ttk.Frame(tracks_box)
        list_frame.pack(fill=tk.BOTH, expand=True)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        self.track_listbox = tk.Listbox(
            list_frame, selectmode=tk.EXTENDED, exportselection=False
        )
        ysb = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.track_listbox.yview
        )
        self.track_listbox.configure(yscrollcommand=ysb.set)
        self.track_listbox.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        self.track_listbox.bind(
            "<<ListboxSelect>>", lambda _e: self._on_track_selection_changed()
        )

        tb2 = ttk.Frame(tracks_box)
        tb2.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(tb2, text="Up", width=6, command=lambda: self._move_track(-1)).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(tb2, text="Down", width=6, command=lambda: self._move_track(1)).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(tb2, text="Sort", width=6, command=self._sort_tracks).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(
            tb2, text="Auto-Number (1/N…)", command=self._auto_number_tracks
        ).pack(side=tk.RIGHT)

        # --- Right Pane: Notebook (Track Metadata & Sets Manager) ---
        right = ttk.Frame(paned)
        paned.add(right, weight=3)

        ttk.Label(
            right,
            textvariable=self.mode_banner_var,
            font=("TkDefaultFont", 9, "bold"),
        ).pack(anchor=tk.W, pady=(0, 6))

        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        self._build_core_tab()
        self._build_publishing_tab()
        self._build_chapters_transcript_tab()
        self._build_custom_tags_tab()
        self._build_sets_manager_tab()

        # --- Bottom Action Bar ---
        bottom = ttk.Frame(outer)
        bottom.pack(fill=tk.X, pady=(10, 0))

        if self.on_use_template is not None:
            ttk.Button(
                bottom,
                text="Use as Conversion Template",
                command=self._push_template_to_main,
            ).pack(side=tk.LEFT)

        ttk.Button(bottom, text="Close", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(
            bottom, text="Save to MP3(s)", command=self._save_to_selected_tracks
        ).pack(side=tk.RIGHT, padx=(0, 8))

    def _add_batch_checkbox(
        self, parent: ttk.Frame, row: int, field_name: str
    ) -> None:
        chk = ttk.Checkbutton(
            parent, text="Apply", variable=self._batch_vars[field_name]
        )
        chk.grid(row=row, column=0, sticky=tk.W, padx=(0, 6))
        chk.grid_remove()
        self._batch_checks.append(chk)

    def _build_core_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Core & Lecture Tags")
        tab.columnconfigure(2, weight=1)

        def _row_entry(
            r: int,
            field: str,
            label: str,
            var: tk.StringVar,
            values: tuple[str, ...] | None = None,
        ) -> ttk.Widget:
            self._add_batch_checkbox(tab, r, field)
            ttk.Label(tab, text=label, width=22).grid(
                row=r, column=1, sticky=tk.W, pady=3
            )
            if values is not None:
                widget: ttk.Widget = ttk.Combobox(tab, textvariable=var, values=list(values))
            else:
                widget = ttk.Entry(tab, textvariable=var)
            widget.grid(row=r, column=2, sticky="ew", pady=3)
            return widget

        _row_entry(0, "title", "Title (TIT2):", self.title_var)
        _row_entry(1, "speaker", "Speaker / Artist (TPE1):", self.speaker_var)
        _row_entry(2, "album", "Album / Series (TALB):", self.album_var)
        _row_entry(3, "term", "Term (TXXX:TERM):", self.term_var, TERM_SUGGESTIONS)

        self._add_batch_checkbox(tab, 4, "mirror_term_to_group")
        ttk.Label(tab, text="Content Group (TIT1):", width=22).grid(
            row=4, column=1, sticky=tk.W, pady=3
        )
        grp_row = ttk.Frame(tab)
        grp_row.grid(row=4, column=2, sticky="ew", pady=3)
        ttk.Entry(grp_row, textvariable=self.series_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8)
        )
        ttk.Checkbutton(
            grp_row,
            text="Mirror Term into TIT1 when blank",
            variable=self.mirror_term_var,
        ).pack(side=tk.LEFT)

        _row_entry(5, "album_artist", "Album Artist / Host (TPE2):", self.album_artist_var)

        self._add_batch_checkbox(tab, 6, "datetime_str")
        ttk.Label(tab, text="Date & Time (TDRC):", width=22).grid(
            row=6, column=1, sticky=tk.W, pady=3
        )
        dt_row = ttk.Frame(tab)
        dt_row.grid(row=6, column=2, sticky="ew", pady=3)
        ttk.Entry(dt_row, textvariable=self.datetime_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6)
        )
        ttk.Button(dt_row, text="From File mtime", command=self._fill_dt_from_mtime).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(dt_row, text="Now", command=self._fill_dt_now).pack(side=tk.LEFT)

        _row_entry(
            7,
            "lecture_hour",
            "Lecture Hour (TIT3/TXXX):",
            self.lecture_hour_var,
            LECTURE_HOUR_SUGGESTIONS,
        )
        _row_entry(8, "genre", "Genre (TCON):", self.genre_var, GENRE_SUGGESTIONS)
        _row_entry(9, "track_number", "Track # (TRCK, e.g. 1/12):", self.track_num_var)
        _row_entry(10, "disc_number", "Disc / Part # (TPOS):", self.disc_num_var)
        _row_entry(
            11,
            "co_speaker",
            "Co-Speaker (TXXX:CO_SPEAKER):",
            self.co_speaker_var,
        )

    def _build_publishing_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Publishing, Cover Art & Podcast")
        tab.columnconfigure(2, weight=1)

        def _row(
            r: int,
            field: str,
            label: str,
            var: tk.StringVar,
            values: tuple[str, ...] | None = None,
        ) -> None:
            self._add_batch_checkbox(tab, r, field)
            ttk.Label(tab, text=label, width=22).grid(
                row=r, column=1, sticky=tk.W, pady=3
            )
            if values is not None:
                ttk.Combobox(tab, textvariable=var, values=list(values)).grid(
                    row=r, column=2, sticky="ew", pady=3
                )
            else:
                ttk.Entry(tab, textvariable=var).grid(
                    row=r, column=2, sticky="ew", pady=3
                )

        _row(0, "publisher", "Publisher (TPUB):", self.publisher_var)
        _row(1, "copyright_text", "Copyright (TCOP):", self.copyright_var)
        _row(2, "language", "Language (TLAN):", self.language_var, LANGUAGE_SUGGESTIONS)
        _row(3, "comment", "Comment (COMM):", self.comment_var)

        self._add_batch_checkbox(tab, 4, "cover_art_path")
        ttk.Label(tab, text="Cover Art (APIC):", width=22).grid(
            row=4, column=1, sticky=tk.W, pady=3
        )
        art_row = ttk.Frame(tab)
        art_row.grid(row=4, column=2, sticky="ew", pady=3)
        ttk.Entry(art_row, textvariable=self.cover_path_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6)
        )
        ttk.Button(art_row, text="Browse Image…", command=self._browse_cover_art).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(art_row, text="Clear", command=self._clear_cover_art).pack(
            side=tk.LEFT
        )
        ttk.Label(tab, textvariable=self.cover_info_var, foreground="#555555").grid(
            row=5, column=2, sticky="w", pady=(0, 6)
        )

        self._add_batch_checkbox(tab, 6, "podcast_mode")
        ttk.Label(tab, text="Podcast Flags (PCST):", width=22).grid(
            row=6, column=1, sticky=tk.W, pady=3
        )
        pod_row = ttk.Frame(tab)
        pod_row.grid(row=6, column=2, sticky="ew", pady=3)
        ttk.Checkbutton(
            pod_row,
            text="Mark as Podcast (PCST + TGID + TCAT + TDES)",
            variable=self.podcast_var,
        ).pack(side=tk.LEFT)

        ttk.Label(tab, text="Podcast Category (TCAT):", width=22).grid(
            row=7, column=1, sticky=tk.W, pady=3
        )
        ttk.Entry(tab, textvariable=self.podcast_cat_var).grid(
            row=7, column=2, sticky="ew", pady=3
        )
        ttk.Label(tab, text="Podcast Description (TDES):", width=22).grid(
            row=8, column=1, sticky=tk.W, pady=3
        )
        ttk.Entry(tab, textvariable=self.podcast_desc_var).grid(
            row=8, column=2, sticky="ew", pady=3
        )

        ttk.Label(tab, text="Source SHA-256:", width=22).grid(
            row=9, column=1, sticky=tk.W, pady=(10, 3)
        )
        ttk.Entry(tab, textvariable=self.source_sha_var, state="readonly").grid(
            row=9, column=2, sticky="ew", pady=(10, 3)
        )

    def _build_chapters_transcript_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Chapters & Transcript")
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(1, weight=1)
        tab.rowconfigure(3, weight=2)

        ch_hdr = ttk.Frame(tab)
        ch_hdr.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._add_batch_checkbox(ch_hdr, 0, "chapters")
        ttk.Label(
            ch_hdr,
            text="Chapters (CHAP/CTOC) — one per line: MM:SS Title or HH:MM:SS Title",
        ).grid(row=0, column=1, sticky="w")

        self.chapters_text = tk.Text(tab, height=6, wrap=tk.WORD)
        self.chapters_text.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(4, 8))

        tr_hdr = ttk.Frame(tab)
        tr_hdr.grid(row=2, column=0, columnspan=2, sticky="ew")
        self._add_batch_checkbox(tr_hdr, 0, "transcript")
        ttk.Label(tr_hdr, text="Embedded Transcript (USLT / SYLT):").grid(
            row=0, column=1, sticky="w"
        )
        tr_btns = ttk.Frame(tr_hdr)
        tr_btns.grid(row=0, column=2, sticky="e")
        tr_hdr.columnconfigure(2, weight=1)
        ttk.Button(
            tr_btns, text="Import .srt/.txt…", command=self._import_transcript
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            tr_btns, text="Export .srt…", command=lambda: self._export_transcript("srt")
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            tr_btns, text="Export .txt…", command=lambda: self._export_transcript("txt")
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(
            tr_btns, text="Transcribe Audio…", command=self._transcribe_selected_track
        ).pack(side=tk.LEFT)

        self.transcript_text = tk.Text(tab, height=10, wrap=tk.WORD)
        tr_scroll = ttk.Scrollbar(
            tab, orient=tk.VERTICAL, command=self.transcript_text.yview
        )
        self.transcript_text.configure(yscrollcommand=tr_scroll.set)
        self.transcript_text.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
        tr_scroll.grid(row=3, column=1, sticky="ns", pady=(4, 0))
        tab.columnconfigure(0, weight=1)
        tab.columnconfigure(1, weight=0)

    def _build_custom_tags_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Custom TXXX Tags")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        hdr = ttk.Frame(tab)
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self._add_batch_checkbox(hdr, 0, "custom_tags")
        ttk.Label(
            hdr,
            text="Custom TXXX key-value tags (stored as UTF-8 TXXX:<KEY> frames):",
        ).grid(row=0, column=1, sticky="w")

        self.custom_tree = ttk.Treeview(
            tab, columns=("key", "value"), show="headings", height=10
        )
        self.custom_tree.heading("key", text="Tag Key")
        self.custom_tree.heading("value", text="Value")
        self.custom_tree.column("key", width=220)
        self.custom_tree.column("value", width=420)
        self.custom_tree.grid(row=1, column=0, sticky="nsew")
        self.custom_tree.bind("<<TreeviewSelect>>", self._on_custom_tag_selected)

        edit_row = ttk.Frame(tab)
        edit_row.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(edit_row, text="Key:").pack(side=tk.LEFT)
        ttk.Entry(edit_row, textvariable=self.custom_key_var, width=22).pack(
            side=tk.LEFT, padx=(4, 8)
        )
        ttk.Label(edit_row, text="Value:").pack(side=tk.LEFT)
        ttk.Entry(edit_row, textvariable=self.custom_val_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 8)
        )
        ttk.Button(edit_row, text="Add / Update", command=self._upsert_custom_tag).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(edit_row, text="Remove", command=self._remove_custom_tag).pack(
            side=tk.LEFT
        )

    def _build_sets_manager_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Manage Sets & Terms")
        tab.columnconfigure(1, weight=1)

        btn_bar = ttk.Frame(tab)
        btn_bar.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        ttk.Button(btn_bar, text="New Set", command=self._new_set).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(btn_bar, text="Duplicate", command=self._duplicate_set).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(btn_bar, text="Save Set", command=self._save_current_set).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(btn_bar, text="Delete Set", command=self._delete_current_set).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(
            btn_bar,
            text="Apply Set → Tracks",
            command=self._apply_active_set_to_tracks,
        ).pack(side=tk.RIGHT)

        def _srow(
            r: int,
            label: str,
            var: tk.StringVar,
            values: tuple[str, ...] | None = None,
        ) -> None:
            ttk.Label(tab, text=label, width=22).grid(
                row=r, column=0, sticky=tk.W, pady=3
            )
            if values is not None:
                ttk.Combobox(tab, textvariable=var, values=list(values)).grid(
                    row=r, column=1, columnspan=2, sticky="ew", pady=3
                )
            else:
                ttk.Entry(tab, textvariable=var).grid(
                    row=r, column=1, columnspan=2, sticky="ew", pady=3
                )

        _srow(1, "Set / Album Name (TALB):", self.set_name_var)
        _srow(2, "Term (TXXX:TERM):", self.set_term_var, TERM_SUGGESTIONS)
        ttk.Checkbutton(
            tab,
            text="Mirror Term into Content Group (TIT1) when Series is blank",
            variable=self.set_mirror_term_var,
        ).grid(row=3, column=1, columnspan=2, sticky="w", pady=2)
        _srow(4, "Series / Group (TIT1):", self.set_series_var)
        _srow(5, "Album Artist / Host (TPE2):", self.set_album_artist_var)
        _srow(6, "Default Speaker (TPE1):", self.set_speaker_var)
        _srow(7, "Default Date/Time:", self.set_datetime_var)
        _srow(8, "Default Genre (TCON):", self.set_genre_var, GENRE_SUGGESTIONS)
        _srow(9, "Publisher (TPUB):", self.set_publisher_var)
        _srow(10, "Language (TLAN):", self.set_language_var, LANGUAGE_SUGGESTIONS)

        ttk.Label(tab, text="Default Cover Art:", width=22).grid(
            row=11, column=0, sticky=tk.W, pady=3
        )
        ttk.Entry(tab, textvariable=self.set_cover_var).grid(
            row=11, column=1, sticky="ew", pady=3
        )
        ttk.Button(tab, text="Browse…", command=self._browse_set_cover).pack_forget()
        ttk.Button(tab, text="Browse…", command=self._browse_set_cover).grid(
            row=11, column=2, padx=(6, 0), pady=3
        )

        _srow(12, "Default Comment:", self.set_comment_var)
        ttk.Checkbutton(
            tab,
            text="Podcast Mode (PCST/TGID/TCAT/TDES)",
            variable=self.set_podcast_var,
        ).grid(row=13, column=1, columnspan=2, sticky="w", pady=(4, 0))

    # ------------------------------------------------------------------
    # Track list management
    # ------------------------------------------------------------------

    def _add_paths(self, paths: list[Path]) -> None:
        existing = {p.resolve() for p in self._tracks}
        for p in paths:
            rp = p.resolve()
            if rp.is_file() and rp.suffix.lower() in SUPPORTED_TAG_EXTENSIONS:
                if rp not in existing:
                    existing.add(rp)
                    self._tracks.append(rp)
                    self.track_listbox.insert(tk.END, rp.name)

    def _browse_add_files(self) -> None:
        chosen = filedialog.askopenfilenames(
            parent=self,
            title="Select Audio Files to Tag",
            filetypes=[
                ("Supported Audio", "*.mp3 *.m4a *.ogg *.opus *.flac"),
                ("MP3 Files", "*.mp3"),
                ("All Files", "*.*"),
            ],
        )
        if chosen:
            self._add_paths([Path(p) for p in chosen])

    def _browse_add_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, title="Add Folder of Audio Files")
        if not folder:
            return
        found: list[Path] = []
        for ext in SUPPORTED_TAG_EXTENSIONS:
            found.extend(Path(folder).rglob(f"*{ext}"))
        found.sort(key=lambda p: natural_sort_key(p.name))
        self._add_paths(found)

    def _remove_selected_tracks(self) -> None:
        sel = sorted(self.track_listbox.curselection(), reverse=True)
        for idx in sel:
            self.track_listbox.delete(idx)
            del self._tracks[idx]
        self._on_track_selection_changed()

    def _move_track(self, delta: int) -> None:
        sel = self.track_listbox.curselection()
        if len(sel) != 1:
            return
        idx = int(sel[0])
        target = idx + delta
        if not (0 <= target < len(self._tracks)):
            return
        self._tracks[idx], self._tracks[target] = self._tracks[target], self._tracks[idx]
        self._refresh_track_listbox(select_indices=[target])

    def _sort_tracks(self) -> None:
        self._tracks.sort(key=lambda p: natural_sort_key(p.name))
        self._refresh_track_listbox()

    def _refresh_track_listbox(self, select_indices: list[int] | None = None) -> None:
        self.track_listbox.delete(0, tk.END)
        for p in self._tracks:
            self.track_listbox.insert(tk.END, p.name)
        if select_indices:
            for idx in select_indices:
                if 0 <= idx < len(self._tracks):
                    self.track_listbox.selection_set(idx)

    def _auto_number_tracks(self) -> None:
        if not self._tracks:
            return
        total = len(self._tracks)
        updated = 0
        for idx, path in enumerate(self._tracks, start=1):
            try:
                meta = read_audio_metadata(path)
                meta.track_number = f"{idx}/{total}"
                apply_metadata_to_file_and_sync_db(
                    path,
                    meta,
                    db=self.db,
                    set_id=self._active_set_id or None,
                    fields_to_write={"track_number"},
                )
                updated += 1
            except Exception as exc:
                self.logger.warning("Auto-number failed for %s: %s", path, exc)
        if len(self.track_listbox.curselection()) == 1:
            self._on_track_selection_changed()
        if self.on_saved is not None:
            self.on_saved()
        messagebox.showinfo(
            "Tracks Numbered",
            f"Updated TRCK (1/{total} … {total}/{total}) on {updated} file(s).",
            parent=self,
        )

    # ------------------------------------------------------------------
    # Track selection & loading
    # ------------------------------------------------------------------

    def _set_batch_mode(self, enabled: bool) -> None:
        self._batch_mode = enabled
        for chk in self._batch_checks:
            if enabled:
                chk.grid()
            else:
                chk.grid_remove()

    def _on_track_selection_changed(self) -> None:
        sel = [int(i) for i in self.track_listbox.curselection()]
        if not sel:
            self._set_batch_mode(False)
            self.mode_banner_var.set(
                f"{len(self._tracks)} track(s) loaded. Select 1 track to edit or multiple for batch edit."
            )
            return
        if len(sel) == 1:
            self._set_batch_mode(False)
            path = self._tracks[sel[0]]
            self.mode_banner_var.set(f"Editing single track: {path.name}")
            try:
                meta = read_audio_metadata(path)
            except Exception as exc:
                messagebox.showerror(
                    "Read Error", f"Could not read tags from {path.name}:\n{exc}", parent=self
                )
                meta = AudioMetadata()
            self._load_meta_into_form(meta)
        else:
            self._set_batch_mode(True)
            self.mode_banner_var.set(
                f"Batch editing {len(sel)} selected tracks — check 'Apply' beside fields you want to overwrite."
            )

    def _load_meta_into_form(self, meta: AudioMetadata) -> None:
        self.title_var.set(meta.title)
        self.speaker_var.set(meta.speaker)
        self.co_speaker_var.set(meta.co_speaker)
        self.album_var.set(meta.album)
        self.term_var.set(meta.term)
        self.mirror_term_var.set(meta.mirror_term_to_group)
        self.series_var.set(meta.series)
        self.album_artist_var.set(meta.album_artist)
        self.datetime_var.set(meta.datetime_str)
        self.lecture_hour_var.set(meta.lecture_hour)
        self.genre_var.set(meta.genre)
        self.track_num_var.set(meta.track_number)
        self.disc_num_var.set(meta.disc_number)
        self.publisher_var.set(meta.publisher)
        self.copyright_var.set(meta.copyright_text)
        self.language_var.set(meta.language)
        self.comment_var.set(meta.comment)
        self.cover_path_var.set(meta.cover_art_path)
        self.cover_info_var.set(meta.cover_art_info or "(None embedded)")
        self.podcast_var.set(meta.podcast_mode)
        self.podcast_cat_var.set(meta.podcast_category)
        self.podcast_desc_var.set(meta.podcast_desc)
        self.source_sha_var.set(meta.source_sha256)
        self._loaded_synced_lyrics = list(meta.synced_lyrics)

        self.chapters_text.delete("1.0", tk.END)
        self.chapters_text.insert("1.0", format_chapters_text(meta.chapters))

        self.transcript_text.delete("1.0", tk.END)
        self.transcript_text.insert("1.0", meta.transcript)

        for iid in self.custom_tree.get_children():
            self.custom_tree.delete(iid)
        for k, v in sorted(meta.custom_tags.items()):
            self.custom_tree.insert("", tk.END, values=(k, v))

    def _collect_meta_from_form(self) -> AudioMetadata:
        custom_tags: dict[str, str] = {}
        for iid in self.custom_tree.get_children():
            vals = self.custom_tree.item(iid, "values")
            if len(vals) >= 2 and str(vals[0]).strip():
                custom_tags[str(vals[0]).strip()] = str(vals[1])
        return AudioMetadata(
            title=self.title_var.get().strip(),
            speaker=self.speaker_var.get().strip(),
            co_speaker=self.co_speaker_var.get().strip(),
            album=self.album_var.get().strip(),
            series=self.series_var.get().strip(),
            album_artist=self.album_artist_var.get().strip(),
            datetime_str=self.datetime_var.get().strip(),
            term=self.term_var.get().strip(),
            mirror_term_to_group=bool(self.mirror_term_var.get()),
            lecture_hour=self.lecture_hour_var.get().strip(),
            track_number=self.track_num_var.get().strip(),
            disc_number=self.disc_num_var.get().strip(),
            genre=self.genre_var.get().strip(),
            publisher=self.publisher_var.get().strip(),
            copyright_text=self.copyright_var.get().strip(),
            language=self.language_var.get().strip(),
            comment=self.comment_var.get().strip(),
            cover_art_path=self.cover_path_var.get().strip(),
            cover_art_info=(
                ""
                if self.cover_info_var.get() in ("", "(None)", "(None embedded)", "(Cleared)")
                else self.cover_info_var.get()
            ),
            podcast_mode=bool(self.podcast_var.get()),
            podcast_category=self.podcast_cat_var.get().strip(),
            podcast_desc=self.podcast_desc_var.get().strip(),
            source_sha256=self.source_sha_var.get().strip(),
            transcript=self.transcript_text.get("1.0", tk.END).strip(),
            synced_lyrics=list(self._loaded_synced_lyrics),
            chapters=parse_chapters_text(self.chapters_text.get("1.0", tk.END)),
            custom_tags=custom_tags,
        )

    # ------------------------------------------------------------------
    # Field helpers
    # ------------------------------------------------------------------

    def _fill_dt_from_mtime(self) -> None:
        sel = [int(i) for i in self.track_listbox.curselection()]
        if not sel:
            return
        try:
            self.datetime_var.set(datetime_from_file_mtime(self._tracks[sel[0]]))
        except OSError as exc:
            messagebox.showwarning("File Stat Failed", str(exc), parent=self)

    def _fill_dt_now(self) -> None:
        self.datetime_var.set(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    def _browse_cover_art(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Select Cover Art Image",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.webp"), ("All Files", "*.*")],
        )
        if chosen:
            self.cover_path_var.set(chosen)
            self.cover_info_var.set(f"Pending image: {Path(chosen).name}")

    def _clear_cover_art(self) -> None:
        self.cover_path_var.set("__CLEAR__")
        self.cover_info_var.set("(Cleared)")

    def _browse_set_cover(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Select Default Set Cover Art",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.webp"), ("All Files", "*.*")],
        )
        if chosen:
            self.set_cover_var.set(chosen)

    def _on_custom_tag_selected(self, _event: tk.Event) -> None:
        sel = self.custom_tree.selection()
        if not sel:
            return
        vals = self.custom_tree.item(sel[0], "values")
        if len(vals) >= 2:
            self.custom_key_var.set(str(vals[0]))
            self.custom_val_var.set(str(vals[1]))

    def _upsert_custom_tag(self) -> None:
        k = self.custom_key_var.get().strip()
        v = self.custom_val_var.get().strip()
        if not k:
            return
        for iid in self.custom_tree.get_children():
            if self.custom_tree.item(iid, "values")[0] == k:
                self.custom_tree.item(iid, values=(k, v))
                return
        self.custom_tree.insert("", tk.END, values=(k, v))

    def _remove_custom_tag(self) -> None:
        for iid in self.custom_tree.selection():
            self.custom_tree.delete(iid)

    def _import_transcript(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Import Transcript",
            filetypes=[("Transcripts", "*.srt *.txt"), ("All Files", "*.*")],
        )
        if not chosen:
            return
        p = Path(chosen)
        raw = p.read_text(encoding="utf-8", errors="replace")
        if p.suffix.lower() == ".srt":
            plain, segments = parse_srt_to_text_and_segments(raw)
            self._loaded_synced_lyrics = segments
        else:
            plain = raw.strip()
            self._loaded_synced_lyrics = []
        self.transcript_text.delete("1.0", tk.END)
        self.transcript_text.insert("1.0", plain)

    def _export_transcript(self, fmt: str) -> None:
        text = self.transcript_text.get("1.0", tk.END).strip()
        if not text:
            messagebox.showinfo("Empty Transcript", "There is no transcript text to export.", parent=self)
            return
        chosen = filedialog.asksaveasfilename(
            parent=self,
            title=f"Export Transcript (.{fmt})",
            defaultextension=f".{fmt}",
            filetypes=[(f"{fmt.upper()} Files", f"*.{fmt}"), ("All Files", "*.*")],
        )
        if not chosen:
            return
        if fmt == "srt":
            content = export_transcript_to_srt(text, self._loaded_synced_lyrics)
        else:
            content = text + "\n"
        Path(chosen).write_text(content, encoding="utf-8")

    def _transcribe_selected_track(self) -> None:
        sel = [int(i) for i in self.track_listbox.curselection()]
        if len(sel) != 1:
            messagebox.showinfo(
                "Select One Track",
                "Select a single audio track on the left to transcribe it here.",
                parent=self,
            )
            return
        target = self._tracks[sel[0]]

        def _run_tr(opts: TranscriptionOptions) -> None:
            self._transcription_opts = opts
            cancel_evt = threading.Event()
            self.mode_banner_var.set(f"Transcribing {target.name}… please wait.")
            self.update_idletasks()
            try:
                res = transcribe_and_embed(
                    target,
                    opts,
                    db=self.db,
                    cancel_event=cancel_evt,
                    ffmpeg_exe=self.ffmpeg_exe,
                )
                self._loaded_synced_lyrics = list(res.segments)
                self.transcript_text.delete("1.0", tk.END)
                self.transcript_text.insert("1.0", res.text)
                self.mode_banner_var.set(f"Transcribed & embedded: {target.name}")
                if self.on_saved is not None:
                    self.on_saved()
            except Exception as exc:
                self.mode_banner_var.set(f"Transcription failed: {exc}")
                messagebox.showerror("Transcription Failed", str(exc), parent=self)

        TranscriptionDialog(
            self,
            self._transcription_opts,
            run_button_label="Transcribe Now",
            on_confirm=_run_tr,
        )

    # ------------------------------------------------------------------
    # Sets / Albums CRUD
    # ------------------------------------------------------------------

    def _reload_sets(self, select_set_id: str = "") -> None:
        sets = self.db.list_album_sets()
        self._sets_by_id = {s.set_id: s for s in sets}
        labels = ["(No Set Selected)"] + [
            f"{s.name} [{s.term}]" if s.term else s.name for s in sets
        ]
        self.set_combo.configure(values=labels)
        if select_set_id and select_set_id in self._sets_by_id:
            s = self._sets_by_id[select_set_id]
            label = f"{s.name} [{s.term}]" if s.term else s.name
            self.set_choice_var.set(label)
            self._load_set_into_form(s)
        else:
            self.set_choice_var.set("(No Set Selected)")

    def _selected_set_from_combo(self) -> AlbumSet | None:
        choice = self.set_choice_var.get()
        for s in self._sets_by_id.values():
            label = f"{s.name} [{s.term}]" if s.term else s.name
            if label == choice:
                return s
        return None

    def _on_set_combo_selected(self, _event: tk.Event | None = None) -> None:
        s = self._selected_set_from_combo()
        if s is not None:
            self._active_set_id = s.set_id
            self._load_set_into_form(s)
        else:
            self._active_set_id = ""

    def _load_set_into_form(self, s: AlbumSet) -> None:
        self.set_name_var.set(s.name)
        self.set_term_var.set(s.term)
        self.set_mirror_term_var.set(s.mirror_term_to_group)
        self.set_series_var.set(s.series)
        self.set_album_artist_var.set(s.album_artist)
        self.set_speaker_var.set(s.default_speaker)
        self.set_datetime_var.set(s.default_datetime)
        self.set_genre_var.set(s.default_genre)
        self.set_publisher_var.set(s.publisher)
        self.set_language_var.set(s.language)
        self.set_cover_var.set(s.cover_art_path)
        self.set_comment_var.set(s.default_comment)
        self.set_podcast_var.set(s.podcast_mode)

    def _collect_set_from_form(self, set_id: str) -> AlbumSet:
        return AlbumSet(
            set_id=set_id,
            name=self.set_name_var.get().strip(),
            series=self.set_series_var.get().strip(),
            term=self.set_term_var.get().strip(),
            mirror_term_to_group=bool(self.set_mirror_term_var.get()),
            album_artist=self.set_album_artist_var.get().strip(),
            default_speaker=self.set_speaker_var.get().strip(),
            default_datetime=self.set_datetime_var.get().strip(),
            default_genre=self.set_genre_var.get().strip() or "Lecture",
            publisher=self.set_publisher_var.get().strip(),
            language=self.set_language_var.get().strip(),
            cover_art_path=self.set_cover_var.get().strip(),
            default_comment=self.set_comment_var.get().strip(),
            podcast_mode=bool(self.set_podcast_var.get()),
        )

    def _new_set(self) -> None:
        self._active_set_id = ""
        self.set_choice_var.set("(No Set Selected)")
        self._load_set_into_form(AlbumSet(set_id="", name=""))
        self.notebook.select(4)

    def _duplicate_set(self) -> None:
        name = self.set_name_var.get().strip()
        if not name:
            return
        new_id = uuid.uuid4().hex[:12]
        dup = self._collect_set_from_form(new_id)
        dup.name = f"{name} (Copy)"
        saved = self.db.upsert_album_set(dup)
        self._active_set_id = saved.set_id
        self._reload_sets(select_set_id=saved.set_id)

    def _save_current_set(self) -> None:
        name = self.set_name_var.get().strip()
        if not name:
            messagebox.showwarning(
                "Missing Set Name", "Please enter a Set / Album Name.", parent=self
            )
            return
        sid = self._active_set_id or uuid.uuid4().hex[:12]
        album_set = self._collect_set_from_form(sid)
        try:
            saved = self.db.upsert_album_set(album_set)
        except Exception as exc:
            messagebox.showerror("Save Set Failed", str(exc), parent=self)
            return
        self._active_set_id = saved.set_id
        self._reload_sets(select_set_id=saved.set_id)
        if self.on_saved is not None:
            self.on_saved()
        messagebox.showinfo("Set Saved", f"Saved Lecture Set '{saved.name}'.", parent=self)

    def _delete_current_set(self) -> None:
        s = self._selected_set_from_combo()
        if s is None:
            return
        if not messagebox.askyesno(
            "Delete Set", f"Delete Lecture Set '{s.name}'?", parent=self
        ):
            return
        self.db.delete_album_set(s.set_id)
        self._active_set_id = ""
        self._reload_sets()
        if self.on_saved is not None:
            self.on_saved()

    def _apply_active_set_to_tracks(self) -> None:
        s = self._selected_set_from_combo()
        if s is None:
            if not self.set_name_var.get().strip():
                messagebox.showinfo(
                    "No Set Selected",
                    "Select or create a Lecture Set first.",
                    parent=self,
                )
                return
            s = self._collect_set_from_form(self._active_set_id or "")

        set_meta = s.to_metadata()
        self.album_var.set(set_meta.album)
        self.term_var.set(set_meta.term)
        self.mirror_term_var.set(set_meta.mirror_term_to_group)
        self.series_var.set(set_meta.series)
        self.album_artist_var.set(set_meta.album_artist)
        if set_meta.speaker:
            self.speaker_var.set(set_meta.speaker)
        if set_meta.datetime_str:
            self.datetime_var.set(set_meta.datetime_str)
        if set_meta.genre:
            self.genre_var.set(set_meta.genre)
        if set_meta.publisher:
            self.publisher_var.set(set_meta.publisher)
        if set_meta.language:
            self.language_var.set(set_meta.language)
        if set_meta.cover_art_path:
            self.cover_path_var.set(set_meta.cover_art_path)
            self.cover_info_var.set(f"Set cover: {Path(set_meta.cover_art_path).name}")
        if set_meta.comment:
            self.comment_var.set(set_meta.comment)
        self.podcast_var.set(set_meta.podcast_mode)

        sel = [int(i) for i in self.track_listbox.curselection()]
        targets = [self._tracks[i] for i in sel] if sel else list(self._tracks)
        if not targets:
            return
        if not messagebox.askyesno(
            "Apply Set to Tracks",
            f"Write Lecture Set '{s.name}' fields (Album, Term, Speaker, Genre, Cover, etc.) to {len(targets)} track(s)?",
            parent=self,
        ):
            return

        fields = {
            "album",
            "term",
            "mirror_term_to_group",
            "series",
            "album_artist",
            "genre",
            "publisher",
            "language",
            "podcast_mode",
        }
        if set_meta.speaker:
            fields.add("speaker")
        if set_meta.datetime_str:
            fields.add("datetime_str")
        if set_meta.cover_art_path:
            fields.add("cover_art_path")
        if set_meta.comment:
            fields.add("comment")

        updated = 0
        for p in targets:
            try:
                apply_metadata_to_file_and_sync_db(
                    p,
                    set_meta,
                    db=self.db,
                    set_id=s.set_id or None,
                    fields_to_write=fields,
                )
                updated += 1
            except Exception as exc:
                self.logger.warning("Failed applying set to %s: %s", p, exc)
        if self.on_saved is not None:
            self.on_saved()
        messagebox.showinfo(
            "Set Applied",
            f"Applied Lecture Set '{s.name}' to {updated} file(s).",
            parent=self,
        )

    # ------------------------------------------------------------------
    # Save / Push Template
    # ------------------------------------------------------------------

    def _save_to_selected_tracks(self) -> None:
        sel = [int(i) for i in self.track_listbox.curselection()]
        if not sel:
            if len(self._tracks) == 1:
                sel = [0]
            else:
                messagebox.showinfo(
                    "No Tracks Selected",
                    "Select one or more tracks on the left to save.",
                    parent=self,
                )
                return

        meta = self._collect_meta_from_form()
        fields_to_write: set[str] | None = None
        if len(sel) > 1:
            fields_to_write = {
                k for k, var in self._batch_vars.items() if var.get()
            }
            if not fields_to_write:
                messagebox.showinfo(
                    "No Batch Fields Checked",
                    "In multi-track batch mode, check 'Apply' beside at least one field to update.",
                    parent=self,
                )
                return

        saved_count = 0
        errors: list[str] = []
        for idx in sel:
            path = self._tracks[idx]
            try:
                apply_metadata_to_file_and_sync_db(
                    path,
                    meta,
                    db=self.db,
                    set_id=self._active_set_id or None,
                    fields_to_write=fields_to_write,
                )
                saved_count += 1
            except Exception as exc:
                errors.append(f"{path.name}: {exc}")

        if len(sel) == 1 and saved_count == 1:
            self._on_track_selection_changed()
        if self.on_saved is not None:
            self.on_saved()

        if errors:
            messagebox.showwarning(
                "Saved With Errors",
                f"Saved {saved_count} file(s). Errors:\n" + "\n".join(errors[:6]),
                parent=self,
            )
        else:
            messagebox.showinfo(
                "Metadata Saved",
                f"Updated ID3 tags and SQLite checksums on {saved_count} file(s).",
                parent=self,
            )

    def _push_template_to_main(self) -> None:
        if self.on_use_template is None:
            return
        meta = self._collect_meta_from_form()
        self.on_use_template(meta, self._active_set_id)
        messagebox.showinfo(
            "Template Updated",
            "Current tags/set will be used for conversion-time tagging.",
            parent=self,
        )
