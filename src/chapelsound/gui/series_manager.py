"""Series Manager dialog: edit week mappings and cascade series renames."""

from __future__ import annotations

from collections.abc import Callable
import logging
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from chapelsound.db import LectureIndexDB
from chapelsound.gui.tooltip import add_tooltip
from chapelsound.models import NamerSeries
from chapelsound.namer.models import NamerConfig
from chapelsound.namer.naming import format_series_names
from chapelsound.namer.planner import scan_existing_recordings
from chapelsound.namer.series import rename_series


class SeriesManagerDialog(tk.Toplevel):
    """List and edit lecture-series week mappings; optionally rename existing files."""

    def __init__(
        self,
        parent: tk.Misc,
        db: LectureIndexDB,
        config: NamerConfig,
        logger: logging.Logger,
        on_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Lecture Series Manager")
        self.geometry("760x480")
        self.minsize(620, 380)
        self.transient(parent)
        self.bind("<Escape>", lambda _event: self.destroy())

        self.db = db
        self.config = config
        self.logger = logger
        self._on_changed = on_changed
        self._rows: dict[str, tuple[int | None, str, str, str, str]] = {}
        self.status_var = tk.StringVar(value="")

        outer = ttk.Frame(self, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text=(
                "Edit the week-to-series mapping used by the Auto Namer. "
                "Renaming a series can also rename its folders/files and retag audio."
            ),
            wraplength=720,
            justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(0, 8))

        columns = ("week", "series", "term", "source")
        self.tree = ttk.Treeview(
            outer, columns=columns, show="headings", selectmode="browse"
        )
        self.tree.heading("week", text="Week")
        self.tree.heading("series", text="Series")
        self.tree.heading("term", text="Term")
        self.tree.heading("source", text="Source")
        self.tree.column("week", width=70, anchor=tk.CENTER, stretch=False)
        self.tree.column("series", width=320)
        self.tree.column("term", width=150)
        self.tree.column("source", width=120, stretch=False)
        scroll = ttk.Scrollbar(outer, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<Double-1>", lambda _event: self._rename_selected())

        buttons = ttk.Frame(self)
        buttons.pack(fill=tk.X, pady=(8, 0))
        add_btn = ttk.Button(
            buttons, text="Add / Update Week…", command=self._add_or_update
        )
        add_btn.pack(side=tk.LEFT)
        rename_btn = ttk.Button(
            buttons, text="Rename Series…", command=self._rename_selected
        )
        rename_btn.pack(side=tk.LEFT, padx=(6, 0))
        remove_btn = ttk.Button(
            buttons, text="Remove Mapping", command=self._remove_mapping
        )
        remove_btn.pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side=tk.RIGHT)
        add_tooltip(
            add_btn,
            "Create or replace the series name for one ISO week number.",
        )
        add_tooltip(
            rename_btn,
            "Rename the selected series in folders, filenames, tags, and the index.",
        )
        add_tooltip(
            remove_btn,
            "Delete only the week mapping from SQLite; existing files are untouched.",
        )

        ttk.Label(self, textvariable=self.status_var, padding=(10, 0, 10, 8)).pack(
            fill=tk.X
        )
        self._refresh()

    def _refresh(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._rows.clear()

        seen: set[tuple[int | None, str]] = set()

        def add_row(
            week: int | None, name: str, term: str, series_id: str, source: str
        ) -> None:
            key = (week, name.casefold())
            if not name.strip() or key in seen:
                return
            seen.add(key)
            iid = self.tree.insert(
                "",
                tk.END,
                values=(
                    f"{week:02d}" if week is not None else "-",
                    name,
                    term,
                    source,
                ),
            )
            self._rows[iid] = (week, name, term, series_id, source)

        for entry in self.db.list_namer_series():
            add_row(
                entry.week_number,
                entry.name,
                entry.term,
                entry.series_id,
                "SQLite",
            )

        index = scan_existing_recordings(self.config.recordings_dir)
        for week, names in sorted(index.week_series.items()):
            for name in names:
                add_row(week, name, "", "", "Folder")
        for name in index.known_series:
            if not any(row[1].casefold() == name.casefold() for row in self._rows.values()):
                add_row(None, name, "", "", "Folder")

        self.status_var.set(f"{len(self._rows)} series row(s).")

    def _selected(self) -> tuple[int | None, str, str, str, str] | None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo(
                "No Selection", "Select a series row first.", parent=self
            )
            return None
        return self._rows.get(selection[0])

    def _notify_changed(self) -> None:
        if self._on_changed is not None:
            self._on_changed()

    def _add_or_update(self) -> None:
        week = simpledialog.askinteger(
            "Week Number",
            "ISO week number (1-53):",
            parent=self,
            minvalue=1,
            maxvalue=53,
        )
        if week is None:
            return
        existing = next(
            (e for e in self.db.list_namer_series() if e.week_number == week), None
        )
        name = simpledialog.askstring(
            "Series Name",
            f"Series for week {week:02d}:",
            initialvalue=existing.name if existing else "",
            parent=self,
        )
        if name is None or not name.strip():
            return
        if existing is not None and existing.name != name.strip():
            if not messagebox.askyesno(
                "Replace Mapping",
                f"Week {week:02d} is currently '{existing.name}'.\n"
                f"Replace it with '{name.strip()}'?",
                parent=self,
            ):
                return
        self.db.upsert_namer_series(
            NamerSeries(
                series_id=f"w{week:02d}",
                week_number=week,
                name=name.strip(),
                term=existing.term if existing else "",
            )
        )
        self._refresh()
        self._notify_changed()

    def _rename_selected(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        _week, old_name, _term, _series_id, _source = selected
        new_name = simpledialog.askstring(
            "Rename Series",
            f"New name for '{old_name}':",
            initialvalue=old_name,
            parent=self,
        )
        if new_name is None or not new_name.strip() or new_name.strip() == old_name:
            return

        recordings_dir = self.config.recordings_dir
        has_folders = recordings_dir is not None and recordings_dir.is_dir()
        rename_folders = False
        retag_audio = False
        if has_folders:
            rename_folders = messagebox.askyesno(
                "Rename Folders?",
                "Also rename matching week/cross-week folders and audio filenames?",
                parent=self,
            )
            retag_audio = messagebox.askyesno(
                "Retag Audio?",
                "Update Album/Series tags in existing MP3/FLAC files?",
                parent=self,
            )

        result = None
        if has_folders:
            result = rename_series(
                recordings_dir,
                old_name,
                new_name.strip(),
                rename_folders=rename_folders,
                rename_files=rename_folders,
                retag_audio=retag_audio,
                db=self.db,
                logger=self.logger,
            )

        old_folder, _ = format_series_names(old_name)
        new_folder, _ = format_series_names(new_name.strip())
        mapping_updated = self.db.rename_namer_series(old_folder, new_folder)

        self._refresh()
        self._notify_changed()

        lines: list[str] = []
        if result is not None:
            lines.append(f"Folders renamed: {len(result.renamed_folders)}")
            lines.append(f"Files renamed: {len(result.renamed_files)}")
            lines.append(f"Audio files retagged: {len(result.retagged_files)}")
            lines.append(f"Index records updated: {result.db_records_updated}")
        lines.append(f"Series mappings updated: {mapping_updated}")
        if result is not None and result.errors:
            lines.append("")
            lines.append("Errors:")
            lines.extend(result.errors[:8])
            messagebox.showwarning(
                "Series Rename Finished With Errors",
                "\n".join(lines),
                parent=self,
            )
        else:
            messagebox.showinfo(
                "Series Renamed", "\n".join(lines), parent=self
            )

    def _remove_mapping(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        _week, name, _term, series_id, _source = selected
        if not series_id:
            messagebox.showinfo(
                "No SQLite Mapping",
                f"'{name}' was discovered from folders and has no week mapping to remove.",
                parent=self,
            )
            return
        if not messagebox.askyesno(
            "Remove Mapping",
            f"Remove the week mapping for '{name}'?\n\nExisting audio files are not deleted.",
            parent=self,
        ):
            return
        self.db.delete_namer_series(series_id)
        self._refresh()
        self._notify_changed()
