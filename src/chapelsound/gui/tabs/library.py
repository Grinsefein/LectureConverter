"""Main Tkinter application window for ChapelSound LectureConverter."""

from __future__ import annotations

import contextlib
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from chapelsound.config import (
    ALTERED_TAG_STATES,
    RENAMED_FILE_STATES,
    STATE_FILTER_GROUPS,
    STATE_FILTER_NAMES,
)
from chapelsound.ffmpeg_runner import find_ffmpeg_executable
from chapelsound.fs_utils import (
    common_source_root,
    compute_sha256_cancellable,
    format_bytes,
    format_checksum_short,
    format_file_state_label_plain,
    format_timestamp_display,
    is_cloud_only_path,
    natural_sort_key,
    normalize_path,
)
from chapelsound.gui.dialogs import (
    LectureDetailsDialog,
    TranscriptionDialog,
)
from chapelsound.gui.metadata_dialog import (
    SUPPORTED_TAG_EXTENSIONS,
)
from chapelsound.gui.tooltip import (
    add_tooltip,
    add_tree_cell_tooltip,
    add_tree_heading_tooltips,
)
from chapelsound.models import (
    TranscriptionOptions,
)
from chapelsound.scanner import scan_wav_files_into_index
from chapelsound.transcriber import run_transcription_job


class LibraryTabMixin:
    # Keep the first view narrow enough to avoid horizontal scrolling on a
    # 1080-wide window; everything else is available from the Columns menu.
    DEFAULT_VISIBLE_COLUMNS = (
        "rel_key",
        "status",
        "file_state",
        "wav_size",
        "notes",
    )

    def _build_library_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(2, weight=1)

        header = ttk.Frame(parent)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ttk.Label(header, text="Library").pack(
            side=tk.LEFT
        )
        ttk.Label(
            header,
            text="Every audio file the app has seen, with its conversion status.",
        ).pack(side=tk.LEFT, padx=(12, 0))
        self.scan_btn = ttk.Button(
            header,
            text="Scan source folder",
            command=lambda: self.start_scan(deep_verify=False),
        )
        self.scan_btn.pack(side=tk.RIGHT)
        self.deep_scan_btn = ttk.Button(
            header,
            text="Verify checksums",
            command=lambda: self.start_scan(deep_verify=True),
        )
        self.deep_scan_btn.pack(side=tk.RIGHT, padx=(0, 8))

        filter_row = ttk.Frame(parent)
        filter_row.grid(row=1, column=0, sticky="ew", pady=(0, 8))

        ttk.Label(filter_row, text="Status:").pack(side=tk.LEFT)
        self.status_combo = ttk.Combobox(
            filter_row,
            textvariable=self.status_filter_var,
            values=list(self.STATUS_FILTER_LABELS),
            width=11,
            state="readonly",
        )
        self.status_combo.pack(side=tk.LEFT, padx=(4, 10))
        self.status_combo.bind(
            "<<ComboboxSelected>>",
            lambda _e: self._reset_library_page_and_refresh(),
        )
        add_tooltip(self.status_combo, "Filter rows by conversion status.")

        ttk.Label(filter_row, text="Integrity:").pack(side=tk.LEFT)
        self.state_combo = ttk.Combobox(
            filter_row,
            textvariable=self.state_filter_var,
            values=list(STATE_FILTER_NAMES),
            width=15,
            state="readonly",
        )
        self.state_combo.pack(side=tk.LEFT, padx=(4, 10))
        self.state_combo.bind(
            "<<ComboboxSelected>>",
            lambda _e: self._reset_library_page_and_refresh(),
        )
        add_tooltip(
            self.state_combo,
            "Filter by integrity state (OK, changed, cloud-only, unreadable).",
        )

        ttk.Label(filter_row, text="Search:").pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(
            filter_row, textvariable=self.search_var, width=24
        )
        self.search_entry.pack(side=tk.LEFT, padx=(4, 6))
        self.search_entry.bind("<KeyRelease>", self._on_search_key_release)
        add_tooltip(
            self.search_entry,
            "Search source paths, tags, notes and checksums (Ctrl+F).",
        )

        ttk.Button(
            filter_row, text="Reset filters", command=self._clear_search
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.current_folder_chk = ttk.Checkbutton(
            filter_row,
            text="Only current source folder",
            variable=self.current_folder_only_var,
            command=self._on_current_folder_filter_changed,
        )
        self.current_folder_chk.pack(side=tk.LEFT)

        self._column_vars: dict[str, tk.BooleanVar] = {}
        saved_columns = self.settings.get("library_columns")
        if not isinstance(saved_columns, list) or not saved_columns:
            saved_columns = None
        self.columns_btn = ttk.Menubutton(filter_row, text="Columns ▾")
        columns_menu = tk.Menu(self.columns_btn, tearoff=False)
        for col, text, _width, _anchor in self.COLUMN_DEFS:
            if saved_columns is None:
                visible = col in self.DEFAULT_VISIBLE_COLUMNS
            else:
                visible = col in saved_columns
            if col == "wav_checksum":
                visible = bool(self.show_sha_var.get())
            self._column_vars[col] = tk.BooleanVar(value=visible)
            columns_menu.add_checkbutton(
                label=text,
                variable=self._column_vars[col],
                command=self._on_column_visibility_changed,
            )
        self.columns_btn.configure(menu=columns_menu)
        self.columns_btn.pack(side=tk.RIGHT, padx=(0, 8))
        add_tooltip(
            self.columns_btn,
            "Choose which columns are visible. Fewer columns avoid horizontal "
            "scrolling on small screens.",
        )

        self.clean_missing_btn = ttk.Button(
            filter_row,
            text="Clean missing/moved",
            command=self._clean_missing_and_moved,
        )
        self.clean_missing_btn.pack(side=tk.RIGHT)
        self.clear_db_btn = ttk.Button(
            filter_row, text="Clear index…", command=self._reset_index
        )
        self.clear_db_btn.pack(side=tk.RIGHT, padx=(0, 8))

        table_container = ttk.Frame(parent)
        table_container.grid(row=2, column=0, sticky="nsew")
        table_container.columnconfigure(0, weight=1)
        table_container.rowconfigure(0, weight=1)

        columns = tuple(c[0] for c in self.COLUMN_DEFS)
        self.tree = ttk.Treeview(
            table_container,
            columns=columns,
            show="headings",
            selectmode="extended",
        )
        for col, text, width, anchor in self.COLUMN_DEFS:
            self.tree.heading(
                col, text=text, command=lambda c=col: self._sort_by_column(c)
            )
            self.tree.column(col, width=width, minwidth=60, anchor=anchor)

        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        if sys.platform == "darwin":
            self.tree.bind("<Button-2>", self._on_tree_right_click)
            self.tree.bind("<Control-Button-1>", self._on_tree_right_click)
        self.tree.bind("<Return>", lambda _e: self._ctx_inspect_selected())
        self.tree.bind("<Delete>", lambda _e: self._ctx_remove_selected())
        self.tree.bind("<Control-a>", self._on_select_all_rows)
        self.tree.bind("<Control-A>", self._on_select_all_rows)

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

        self.empty_label = ttk.Label(
            table_container,
            text="No matching files. Try Reset filters or scan a source folder.",
        )

        self._build_tree_context_menu()
        add_tree_heading_tooltips(
            self.tree,
            {
                "rel_key": "Path of the source file relative to the scanned folder.",
                "status": "Done, Waiting, Skipped, Failed, Missing or Moved.",
                "file_state": "Whether the source still matches the index.",
                "wav_checksum": "SHA-256 of the source; detects changes on disk.",
                "wav_size": "Size of the source audio file.",
                "mp3_size": "Size of the converted output, when present.",
                "preset_name": "Encoder preset used for this file.",
                "meta_summary": "Album, set or tag summary.",
                "updated_at": "When the index row last changed.",
                "notes": "Human notes or the last error for this file.",
            },
        )
        add_tree_cell_tooltip(self.tree, "notes")
        self._update_sha_column()

        # Pagination footer: the index can hold thousands of rows, so the
        # table only renders one page at a time.
        self._library_page = 0
        try:
            self._library_page_size = max(
                1, int(self.settings.get("library_page_size", 50))
            )
        except (TypeError, ValueError):
            self._library_page_size = 50
        self._library_total = 0
        self._library_page_var = tk.StringVar(value="Showing 0 of 0")
        self._library_page_size_var = tk.StringVar(
            value=str(self._library_page_size)
        )

        footer = ttk.Frame(parent)
        footer.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(footer, textvariable=self._library_page_var).pack(
            side=tk.LEFT
        )
        ttk.Label(footer, text="Page size:").pack(side=tk.LEFT, padx=(16, 4))
        self.library_page_size_combo = ttk.Combobox(
            footer,
            textvariable=self._library_page_size_var,
            values=("25", "50", "100", "250"),
            width=5,
            state="readonly",
        )
        self.library_page_size_combo.pack(side=tk.LEFT)
        self.library_page_size_combo.bind(
            "<<ComboboxSelected>>", self._on_library_page_size_changed
        )

        self.library_last_btn = ttk.Button(
            footer, text="Last »", width=7, command=self._library_last_page
        )
        self.library_last_btn.pack(side=tk.RIGHT)
        self.library_next_btn = ttk.Button(
            footer, text="Next ›", width=7, command=self._library_next_page
        )
        self.library_next_btn.pack(side=tk.RIGHT, padx=(4, 0))
        self.library_prev_btn = ttk.Button(
            footer, text="‹ Prev", width=7, command=self._library_prev_page
        )
        self.library_prev_btn.pack(side=tk.RIGHT, padx=(4, 0))
        self.library_first_btn = ttk.Button(
            footer, text="« First", width=7, command=self._library_first_page
        )
        self.library_first_btn.pack(side=tk.RIGHT, padx=(4, 0))
        self._update_library_footer(0, 0, 0)

    def _max_library_page(self) -> int:
        return max(0, (self._library_total - 1) // max(1, self._library_page_size))

    def _update_library_footer(
        self, total: int, start: int, page_count: int
    ) -> None:
        if not hasattr(self, "_library_page_var"):
            return
        if total == 0:
            text = "Showing 0 of 0"
        else:
            first = start + 1
            last = start + page_count
            text = f"Showing {first}–{last} of {total}"
        self._library_page_var.set(text)
        has_prev = self._library_page > 0
        has_next = self._library_page < self._max_library_page()
        for button, enabled in (
            (self.library_first_btn, has_prev),
            (self.library_prev_btn, has_prev),
            (self.library_next_btn, has_next),
            (self.library_last_btn, has_next),
        ):
            with contextlib.suppress(tk.TclError):
                button.configure(state=tk.NORMAL if enabled else tk.DISABLED)

    def _goto_library_page(self, page: int) -> None:
        self._library_page = max(0, min(page, self._max_library_page()))
        self.refresh_index_table()

    def _library_first_page(self) -> None:
        self._goto_library_page(0)

    def _library_prev_page(self) -> None:
        self._goto_library_page(self._library_page - 1)

    def _library_next_page(self) -> None:
        self._goto_library_page(self._library_page + 1)

    def _library_last_page(self) -> None:
        self._goto_library_page(self._max_library_page())

    def _on_library_page_size_changed(self, _event: tk.Event | None = None) -> None:
        try:
            size = int(self._library_page_size_var.get())
        except (TypeError, ValueError):
            size = 50
        self._library_page_size = max(1, size)
        self._library_page = 0
        self.refresh_index_table()
        self._schedule_persist_settings()

    def _on_show_sha_changed(self) -> None:
        if hasattr(self, "_column_vars"):
            self._column_vars["wav_checksum"].set(bool(self.show_sha_var.get()))
        self._apply_column_visibility()
        self._persist_settings()

    def _apply_column_visibility(self) -> None:
        if not hasattr(self, "tree") or not hasattr(self, "_column_vars"):
            return
        columns = [c[0] for c in self.COLUMN_DEFS]
        display = [c for c in columns if self._column_vars[c].get()]
        if not display:
            display = ["rel_key"]
        with contextlib.suppress(tk.TclError):
            self.tree.configure(displaycolumns=display)

    def _update_sha_column(self) -> None:
        if hasattr(self, "_column_vars") and "wav_checksum" in self._column_vars:
            self._column_vars["wav_checksum"].set(bool(self.show_sha_var.get()))
        self._apply_column_visibility()

    def _on_column_visibility_changed(self) -> None:
        self._apply_column_visibility()
        self._schedule_persist_settings()

    def _set_library_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else tk.NORMAL
        for widget in (
            self.scan_btn,
            self.deep_scan_btn,
            self.clean_missing_btn,
            self.clear_db_btn,
            self.search_entry,
            self.current_folder_chk,
        ):
            with contextlib.suppress(tk.TclError):
                widget.configure(state=state)
        with contextlib.suppress(tk.TclError):
            self.status_combo.configure(state="disabled" if busy else "readonly")
            self.state_combo.configure(state="disabled" if busy else "readonly")

    def _reset_library_page_and_refresh(self) -> None:
        self._library_page = 0
        self.refresh_index_table()

    def _on_current_folder_filter_changed(self) -> None:
        self._reset_library_page_and_refresh()
        self._schedule_persist_settings()

    def _on_search_key_release(self, _event: tk.Event) -> None:
        self._library_page = 0
        if self._search_after_id is not None:
            self.root.after_cancel(self._search_after_id)
        self._search_after_id = self.root.after(150, self.refresh_index_table)

    def _clear_search(self) -> None:
        self.search_var.set("")
        self.status_filter_var.set("All")
        self.state_filter_var.set("ALL")
        self.current_folder_only_var.set(False)
        self._reset_library_page_and_refresh()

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
            self.STATUS_LABELS.get(
                str(r["status"]).upper(), str(r["status"]).title()
            ),
            format_file_state_label_plain(str(r.get("file_state") or "ok")),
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
        status_filter = self.STATUS_FILTER_LABELS.get(
            self.status_filter_var.get(), self.status_filter_var.get()
        )
        if (
            status_filter
            and status_filter != "ALL"
            and str(r.get("status") or "").upper() != status_filter
        ):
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
            return format_file_state_label_plain(
                str(r.get("file_state") or "")
            ).lower()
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

        self._library_page = 0
        self._update_heading_indicators()
        self.refresh_index_table()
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

        self._library_total = len(rows)
        page_size = max(1, self._library_page_size)
        max_page = self._max_library_page()
        if self._library_page > max_page:
            self._library_page = max_page
        start = self._library_page * page_size
        page_rows = rows[start : start + page_size]

        self._row_cache.clear()
        for r in page_rows:
            iid = str(r["wav_path"])
            self._row_cache[iid] = r
            self.tree.insert(
                "",
                tk.END,
                iid=iid,
                values=self._row_to_tree_values(r),
                tags=(self._determine_row_tag(r),),
            )
        self._update_library_footer(
            self._library_total, start, len(page_rows)
        )

        restored = [iid for iid in selected if self.tree.exists(iid)]
        if restored:
            self.tree.selection_set(restored)
        if yview:
            self.tree.yview_moveto(yview)
        if self.tree.get_children():
            self.empty_label.place_forget()
        else:
            self.empty_label.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
            self.empty_label.lift()

    def _apply_row_update(self, r: dict[str, object]) -> None:
        iid = str(r["wav_path"])
        self._row_cache[iid] = r
        exists_in_tree = self.tree.exists(iid)

        if self._row_matches_active_filter(r):
            values = self._row_to_tree_values(r)
            tag = self._determine_row_tag(r)
            if exists_in_tree:
                self.tree.item(iid, values=values, tags=(tag,))
            elif len(self.tree.get_children()) < self._library_page_size:
                self.tree.insert("", tk.END, iid=iid, values=values, tags=(tag,))
            self.empty_label.place_forget()
        elif exists_in_tree:
            self.tree.delete(iid)
            if not self.tree.get_children():
                self.empty_label.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
                self.empty_label.lift()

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
        """Make F5 refresh whatever the current screen shows."""
        if self.is_busy:
            return
        section = getattr(self, "_nav_section", "library")
        if section == "recordings" and self.namer_workspace is not None:
            self.namer_workspace.rescan()
            return
        if section == "convert":
            with contextlib.suppress(Exception):
                self._update_preflight_summary()
            return
        self.start_scan(deep_verify=False)

    def _on_ctrl_f_focus(self, _event: tk.Event) -> str:
        """Focus the search/filter field that belongs to the current screen."""
        section = getattr(self, "_nav_section", "library")
        if section == "convert":
            self.src_entry.focus_set()
            self.src_entry.select_range(0, tk.END)
            return "break"
        if section == "recordings" and self.namer_workspace is not None:
            self.namer_workspace.focus_set()
            return "break"
        self._select_section("library")
        self.search_entry.focus_set()
        self.search_entry.select_range(0, tk.END)
        return "break"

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
        if (self.worker_thread and self.worker_thread.is_alive()) or self.jobs.is_busy():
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
            token = self.jobs.begin_job(
                "manual_conversion",
                "Transcribing selected files…",
                total=len(targets),
                on_cancel=self.cancel_job,
            )
            if token is None:
                return
            self._active_job_token = token
            self.transcription_opts = opts
            self._persist_settings()
            self.cancel_event.clear()
            self._job_started_at = time.monotonic()
            self._set_progress(stop=True, determinate=True, value=0)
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
        if len(records) > 1 and not messagebox.askyesno(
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
        if (self.worker_thread and self.worker_thread.is_alive()) or self.jobs.is_busy():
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

        label = "Verifying checksums..." if deep_verify else "Refreshing selected rows..."
        token = self.jobs.begin_job(
            "checksum" if deep_verify else "scan",
            label,
            total=len(paths),
            on_cancel=self.cancel_job,
        )
        if token is None:
            return
        self._active_job_token = token

        options = self._build_options(base_dir, output_path)
        self.cancel_event.clear()
        self._job_started_at = time.monotonic()
        self._set_progress(stop=True, determinate=True, value=0)
        self.progress_percent_var.set("0%")
        self.progress_eta_var.set("")
        self._last_output_dir = output_path or base_dir
        self._set_open_output_enabled(False)
        self._set_busy(True, label)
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
        if (self.worker_thread and self.worker_thread.is_alive()) or self.jobs.is_busy():
            messagebox.showinfo(
                "Job In Progress",
                f"Please wait for the active job ({self.jobs.active_label}) to finish.",
                parent=self.root,
            )
            return

        records = self._get_selected_records()
        if not records:
            return

        target_paths = [
            Path(str(r["wav_path"]))
            for r in records
            if Path(str(r["wav_path"])).exists()
        ]
        if not target_paths:
            messagebox.showwarning(
                "Files Not Found",
                "None of the selected source files currently exist on disk.",
            )
            return

        self._persist_settings()
        self._manual_conversion_for_paths(target_paths, force=force)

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

