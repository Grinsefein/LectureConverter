"""Settings dialog for Auto Namer / Recordings folders, rules, and hour slots."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from chapelsound.config import (
    DEFAULT_NAMER_FILENAME_REGEX,
    DEFAULT_NAMER_HOUR_SLOTS,
    DEFAULT_NAMER_HOUR_TOLERANCE_MIN,
    DEFAULT_NAMER_MIN_KEEP_SECONDS,
    DEFAULT_NAMER_TESTIMONY_MAX_SECONDS,
    DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS,
)
from chapelsound.filename_regex import parse_source_filename, validate_source_regex
from chapelsound.gui.tooltip import add_tooltip
from chapelsound.namer.models import HourSlot


class _SlotRowWidgets:
    """One editable lecture hour slot row inside NamerSettingsDialog."""

    def __init__(
        self,
        parent: ttk.Frame,
        slot_data: dict[str, object],
        on_remove: Callable[[_SlotRowWidgets], None],
    ) -> None:
        self.frame = ttk.Frame(parent)
        self.hour_var = tk.StringVar(value=str(slot_data.get("hour", "")))
        alt = slot_data.get("alt_hour")
        self.alt_var = tk.StringVar(value="-" if alt in (None, "") else str(alt))
        self.start_var = tk.StringVar(value=str(slot_data.get("start", "")))
        self.end_var = tk.StringVar(value=str(slot_data.get("end", "")))

        ttk.Entry(self.frame, textvariable=self.hour_var, width=7).grid(
            row=0, column=0, padx=(0, 6), pady=2
        )
        ttk.Entry(self.frame, textvariable=self.alt_var, width=9).grid(
            row=0, column=1, padx=(0, 6), pady=2
        )
        ttk.Entry(self.frame, textvariable=self.start_var, width=10).grid(
            row=0, column=2, padx=(0, 6), pady=2
        )
        ttk.Entry(self.frame, textvariable=self.end_var, width=10).grid(
            row=0, column=3, padx=(0, 6), pady=2
        )
        ttk.Button(
            self.frame,
            text="Remove",
            width=8,
            command=lambda: on_remove(self),
        ).grid(row=0, column=4, pady=2)


class NamerSettingsDialog(tk.Toplevel):
    """Settings editor for Recordings / Auto Namer folders, tables, regex, thresholds, and slots."""

    def __init__(
        self,
        parent: tk.Misc,
        settings: dict[str, object],
        on_save: Callable[[dict[str, object]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Recording Settings")
        self.geometry("760x700")
        self.minsize(680, 560)
        self.transient(parent)

        self._on_save = on_save
        self._slot_rows: list[_SlotRowWidgets] = []

        self.source_dir_var = tk.StringVar(value=str(settings.get("namer_source_dir", "")))
        self.recordings_dir_var = tk.StringVar(
            value=str(settings.get("namer_recordings_dir", ""))
        )
        self.testimony_dir_var = tk.StringVar(
            value=str(settings.get("namer_testimony_dir", ""))
        )
        self.archive_dir_var = tk.StringVar(
            value=str(settings.get("namer_testimony_archive_dir", ""))
        )
        self.testimony_table_var = tk.StringVar(
            value=str(settings.get("namer_testimony_table", ""))
        )
        self.series_table_var = tk.StringVar(
            value=str(settings.get("namer_series_table", ""))
        )
        self.regex_var = tk.StringVar(
            value=str(settings.get("namer_filename_regex", DEFAULT_NAMER_FILENAME_REGEX))
        )
        self.regex_sample_var = tk.StringVar(value="REC20260102_093000.wav")
        self.regex_result_var = tk.StringVar(value="")
        self.testimony_max_sec_var = tk.StringVar(
            value=str(
                settings.get(
                    "namer_testimony_max_seconds", DEFAULT_NAMER_TESTIMONY_MAX_SECONDS
                )
            )
        )
        self.testimony_days_var = tk.StringVar(
            value=str(
                settings.get(
                    "namer_testimony_public_days", DEFAULT_NAMER_TESTIMONY_PUBLIC_DAYS
                )
            )
        )
        self.hour_tolerance_var = tk.StringVar(
            value=str(
                settings.get("namer_hour_tolerance_min", DEFAULT_NAMER_HOUR_TOLERANCE_MIN)
            )
        )
        try:
            min_keep_seconds = int(
                settings.get(
                    "namer_min_keep_seconds", DEFAULT_NAMER_MIN_KEEP_SECONDS
                )
            )
        except (TypeError, ValueError):
            min_keep_seconds = DEFAULT_NAMER_MIN_KEEP_SECONDS
        self.min_keep_seconds_var = tk.StringVar(value=str(min_keep_seconds))
        self.close_on_disconnect_var = tk.BooleanVar(
            value=bool(settings.get("namer_close_on_source_disconnect", True))
        )
        self.autoopen_var = tk.BooleanVar(
            value=bool(settings.get("namer_autoopen_on_drive_insert", False))
        )
        self.auto_scan_var = tk.BooleanVar(
            value=bool(settings.get("recordings_auto_scan", True))
        )
        self.auto_refresh_var = tk.BooleanVar(
            value=bool(settings.get("recordings_auto_refresh", True))
        )
        self.auto_run_var = tk.BooleanVar(
            value=bool(settings.get("recordings_auto_run", False))
        )

        body = ttk.Frame(self, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(1, weight=1)

        dir_fields = [
            ("Source Folder (SD / Recorder):", self.source_dir_var, "dir"),
            ("Recordings Folder:", self.recordings_dir_var, "dir"),
            ("Public Testimony Folder:", self.testimony_dir_var, "dir"),
            ("Testimony Archive Folder:", self.archive_dir_var, "dir"),
            ("Testimony Table (.csv):", self.testimony_table_var, "csv"),
            ("Lecture Series Table (.txt):", self.series_table_var, "txt"),
        ]

        field_help = {
            "Source Folder (SD / Recorder):": "Folder the recorder writes new files into.",
            "Recordings Folder:": "Library root where lectures are organised by week/series.",
            "Public Testimony Folder:": "Public testimonies that expire after the retention period.",
            "Testimony Archive Folder:": "Permanent archive checked before a public testimony is expired.",
            "Testimony Table (.csv):": "Optional CSV mapping dates/periods to testimony speakers.",
            "Lecture Series Table (.txt):": "Optional week-number to series-name mapping.",
        }

        row_idx = 0
        for label_text, var, kind in dir_fields:
            ttk.Label(body, text=label_text).grid(
                row=row_idx, column=0, sticky=tk.W, pady=3, padx=(0, 8)
            )
            entry = ttk.Entry(body, textvariable=var)
            entry.grid(row=row_idx, column=1, sticky="ew", pady=3)
            add_tooltip(entry, field_help[label_text])
            if kind == "dir":
                cmd = lambda v=var, t=label_text: self._browse_dir(v, t)
            elif kind == "csv":
                cmd = lambda v=var: self._browse_file(
                    v,
                    "Select Testimony CSV Table",
                    [("CSV Files", "*.csv"), ("All Files", "*.*")],
                )
            else:
                cmd = lambda v=var: self._browse_file(
                    v,
                    "Select Lecture Series TXT Table",
                    [("Text Files", "*.txt"), ("All Files", "*.*")],
                )
            browse_btn = ttk.Button(body, text="Browse…", command=cmd)
            browse_btn.grid(row=row_idx, column=2, padx=(6, 0), pady=3)
            add_tooltip(
                browse_btn,
                f"Choose the {label_text.rstrip(':').lower()}.",
            )
            row_idx += 1

        ttk.Label(body, text="Filename Regex:").grid(
            row=row_idx, column=0, sticky=tk.W, pady=(8, 2), padx=(0, 8)
        )
        regex_entry = ttk.Entry(body, textvariable=self.regex_var)
        regex_entry.grid(row=row_idx, column=1, columnspan=2, sticky="ew", pady=(8, 2))
        add_tooltip(
            regex_entry,
            "Regex used to parse recording date/time from filenames. Keep the "
            "named groups (?P<date>...) and (?P<time>...).",
        )
        row_idx += 1

        ttk.Label(
            body,
            text="Must contain named groups (?P<date>\\d{8}) and (?P<time>\\d{6}).",
        ).grid(row=row_idx, column=1, columnspan=2, sticky=tk.W, pady=(0, 6))
        row_idx += 1

        test_row = ttk.Frame(body)
        test_row.grid(row=row_idx, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        ttk.Label(test_row, text="Test sample:").pack(side=tk.LEFT)
        sample_entry = ttk.Entry(
            test_row, textvariable=self.regex_sample_var, width=34
        )
        sample_entry.pack(side=tk.LEFT, padx=(6, 6))
        add_tooltip(
            sample_entry,
            "Example filename to test against the regex, e.g. REC20260105_093000.wav.",
        )
        test_btn = ttk.Button(test_row, text="Test Regex", command=self._test_regex)
        test_btn.pack(side=tk.LEFT)
        add_tooltip(
            test_btn,
            "Parse the sample filename with the current regex and show the "
            "detected date/time plus named groups.",
        )
        ttk.Label(
            test_row,
            textvariable=self.regex_result_var,
            wraplength=520,
        ).pack(side=tk.LEFT, padx=(10, 0), fill=tk.X, expand=True)
        row_idx += 1

        nums_frame = ttk.Frame(body)
        nums_frame.grid(row=row_idx, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Label(nums_frame, text="Testimony max seconds:").pack(side=tk.LEFT)
        max_sec_spin = ttk.Spinbox(
            nums_frame,
            from_=1,
            to=86400,
            textvariable=self.testimony_max_sec_var,
            width=7,
        )
        max_sec_spin.pack(side=tk.LEFT, padx=(4, 14))
        add_tooltip(
            max_sec_spin,
            "Recordings at or below this length are classified as testimonies "
            "(default 900 s = 15 min).",
        )

        ttk.Label(nums_frame, text="Public testimony days:").pack(side=tk.LEFT)
        days_spin = ttk.Spinbox(
            nums_frame,
            from_=0,
            to=36500,
            textvariable=self.testimony_days_var,
            width=6,
        )
        days_spin.pack(side=tk.LEFT, padx=(4, 14))
        add_tooltip(
            days_spin,
            "Public testimonies older than this are expired once a verified "
            "archive copy exists. Archive files are never deleted.",
        )

        ttk.Label(nums_frame, text="Hour tolerance (min):").pack(side=tk.LEFT)
        tolerance_spin = ttk.Spinbox(
            nums_frame,
            from_=0,
            to=720,
            textvariable=self.hour_tolerance_var,
            width=5,
        )
        tolerance_spin.pack(side=tk.LEFT, padx=(4, 0))
        add_tooltip(
            tolerance_spin,
            "How far a recording time may drift from an hour slot before the "
            "hour is flagged uncertain.",
        )
        row_idx += 1

        min_keep_frame = ttk.Frame(body)
        min_keep_frame.grid(row=row_idx, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Label(min_keep_frame, text="Minimum keep duration (seconds):").pack(
            side=tk.LEFT
        )
        min_keep_spin = ttk.Spinbox(
            min_keep_frame,
            from_=0,
            to=86400,
            increment=5,
            textvariable=self.min_keep_seconds_var,
            width=8,
        )
        min_keep_spin.pack(side=tk.LEFT, padx=(4, 14))
        add_tooltip(
            min_keep_spin,
            "Recordings shorter than this are auto-marked DELETE (default 60 seconds). "
            "Applies to every recording type. Set to 0 to disable the duration cap. "
            "Files whose duration cannot be probed are kept.",
        )
        ttk.Label(
            min_keep_frame,
            text="0 disables the cap.",
        ).pack(side=tk.LEFT)
        row_idx += 1

        auto_scan_chk = ttk.Checkbutton(
            body,
            text="Scan the source automatically when it appears or the app starts",
            variable=self.auto_scan_var,
        )
        auto_scan_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(6, 2))
        row_idx += 1

        auto_refresh_chk = ttk.Checkbutton(
            body,
            text="Refresh the plan automatically when new files appear",
            variable=self.auto_refresh_var,
        )
        auto_refresh_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(0, 2))
        row_idx += 1

        auto_run_chk = ttk.Checkbutton(
            body,
            text="Run the pipeline automatically when a clean plan is ready (opt-in)",
            variable=self.auto_run_var,
        )
        auto_run_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(0, 2))
        add_tooltip(
            auto_run_chk,
            "Opt-in only. Duplicates, missing folders, or Needs edit rows always block auto-run.",
        )
        row_idx += 1

        autoopen_chk = ttk.Checkbutton(
            body,
            text="Switch to Recordings automatically when the source drive appears",
            variable=self.autoopen_var,
        )
        autoopen_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(0, 2))
        add_tooltip(
            autoopen_chk,
            "Select the Recordings screen and rescan automatically when the configured source drive appears.",
        )
        row_idx += 1

        close_chk = ttk.Checkbutton(
            body,
            text="Clear plan when the source folder/drive disappears",
            variable=self.close_on_disconnect_var,
        )
        close_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(0, 8))
        add_tooltip(
            close_chk,
            "Clear or disable the plan if the source drive is unplugged, so a half-run "
            "batch cannot continue.",
        )
        row_idx += 1

        # Lecture Hour Slots editor
        slots_frame = ttk.LabelFrame(body, text="Lecture Hour Slots", padding=8)
        slots_frame.grid(row=row_idx, column=0, columnspan=3, sticky="nsew", pady=(2, 8))
        body.rowconfigure(row_idx, weight=1)
        row_idx += 1

        hdr = ttk.Frame(slots_frame)
        hdr.pack(fill=tk.X)
        ttk.Label(hdr, text="Hour", width=7).grid(row=0, column=0, padx=(0, 6))
        ttk.Label(hdr, text="Alt Hour", width=9).grid(row=0, column=1, padx=(0, 6))
        ttk.Label(hdr, text="Start (HH:MM)", width=12).grid(row=0, column=2, padx=(0, 6))
        ttk.Label(hdr, text="End (HH:MM)", width=12).grid(row=0, column=3, padx=(0, 6))

        slots_canvas_wrap = ttk.Frame(slots_frame)
        slots_canvas_wrap.pack(fill=tk.BOTH, expand=True, pady=(4, 6))
        self._slots_canvas = tk.Canvas(slots_canvas_wrap, height=150, highlightthickness=0)
        slots_scroll = ttk.Scrollbar(
            slots_canvas_wrap, orient=tk.VERTICAL, command=self._slots_canvas.yview
        )
        self._slots_canvas.configure(yscrollcommand=slots_scroll.set)
        self._slots_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        slots_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._slots_inner = ttk.Frame(self._slots_canvas)
        self._slots_canvas_win = self._slots_canvas.create_window(
            (0, 0), window=self._slots_inner, anchor="nw"
        )
        self._slots_inner.bind(
            "<Configure>",
            lambda _e: self._slots_canvas.configure(
                scrollregion=self._slots_canvas.bbox("all")
            ),
        )

        slot_btns = ttk.Frame(slots_frame)
        slot_btns.pack(fill=tk.X)
        add_slot_btn = ttk.Button(
            slot_btns, text="Add Slot", command=self._add_empty_slot
        )
        add_slot_btn.pack(side=tk.LEFT, padx=(0, 6))
        add_tooltip(
            add_slot_btn,
            "Add another lecture hour slot with its start/end window.",
        )
        reset_slots_btn = ttk.Button(
            slot_btns, text="Reset Default Slots", command=self._reset_default_slots
        )
        reset_slots_btn.pack(side=tk.LEFT)
        add_tooltip(
            reset_slots_btn,
            "Restore the built-in hour slots (09:30, 11:15, 14:00 and so on).",
        )

        raw_slots = settings.get("namer_hour_slots")
        initial_slots = (
            raw_slots
            if isinstance(raw_slots, list) and raw_slots
            else [dict(item) for item in DEFAULT_NAMER_HOUR_SLOTS]
        )
        self._populate_slot_rows(initial_slots)

        btns = ttk.Frame(body)
        btns.grid(row=row_idx, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        cancel_btn = ttk.Button(btns, text="Cancel", command=self.destroy)
        cancel_btn.pack(side=tk.RIGHT)
        add_tooltip(cancel_btn, "Close without saving any changes on this screen.")
        save_btn = ttk.Button(btns, text="Save", command=self._save)
        save_btn.pack(side=tk.RIGHT, padx=(0, 8))
        add_tooltip(save_btn, "Validate and save these recording settings.")

        self.bind("<Escape>", lambda _event: self.destroy())
        self.focus_set()

    def _populate_slot_rows(self, slots: list[dict[str, object]]) -> None:
        for rw in self._slot_rows:
            rw.frame.destroy()
        self._slot_rows.clear()
        for item in slots:
            if isinstance(item, dict):
                self._append_slot_row(item)

    def _append_slot_row(self, slot_data: dict[str, object]) -> None:
        rw = _SlotRowWidgets(self._slots_inner, slot_data, self._remove_slot_row)
        rw.frame.pack(fill=tk.X, anchor=tk.W)
        self._slot_rows.append(rw)

    def _remove_slot_row(self, target: _SlotRowWidgets) -> None:
        if target in self._slot_rows:
            self._slot_rows.remove(target)
        target.frame.destroy()

    def _add_empty_slot(self) -> None:
        next_hr = len(self._slot_rows) + 1
        self._append_slot_row(
            {"hour": next_hr, "alt_hour": None, "start": "09:00", "end": "09:50"}
        )

    def _reset_default_slots(self) -> None:
        self._populate_slot_rows([dict(item) for item in DEFAULT_NAMER_HOUR_SLOTS])

    def _test_regex(self) -> None:
        pattern = self.regex_var.get().strip()
        sample = self.regex_sample_var.get().strip()
        error = validate_source_regex(pattern)
        if error:
            self.regex_result_var.set(error)
            return
        parsed = parse_source_filename(sample, pattern, 0.0)
        if not parsed.matched:
            self.regex_result_var.set(
                "No match (the planner would fall back to the file's modified time)."
            )
            return
        groups = ", ".join(f"{k}={v}" for k, v in parsed.groups.items())
        self.regex_result_var.set(
            f"Match: {parsed.recorded_at:%Y-%m-%d %H:%M:%S}"
            + (f"  ({groups})" if groups else "")
        )

    def _browse_dir(self, var: tk.StringVar, title: str) -> None:
        initial = var.get().strip() or str(Path.home())
        chosen = filedialog.askdirectory(parent=self, title=title, initialdir=initial)
        if chosen:
            var.set(chosen)

    def _browse_file(
        self, var: tk.StringVar, title: str, filetypes: list[tuple[str, str]]
    ) -> None:
        initial = str(Path(var.get().strip()).parent) if var.get().strip() else str(Path.home())
        chosen = filedialog.askopenfilename(
            parent=self, title=title, initialdir=initial, filetypes=filetypes
        )
        if chosen:
            var.set(chosen)

    def _save(self) -> None:
        regex_text = self.regex_var.get().strip()
        try:
            compiled = re.compile(regex_text, re.IGNORECASE)
        except re.error as exc:
            messagebox.showerror("Invalid Regex", f"Filename regex is invalid:\n{exc}", parent=self)
            return
        if "date" not in compiled.groupindex or "time" not in compiled.groupindex:
            messagebox.showerror(
                "Invalid Regex",
                "Filename regex must define named groups (?P<date>...) and (?P<time>...).",
                parent=self,
            )
            return

        try:
            max_sec = int(self.testimony_max_sec_var.get().strip())
            if not (1 <= max_sec <= 86400):
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid Value",
                "Testimony max seconds must be an integer between 1 and 86400.",
                parent=self,
            )
            return

        try:
            public_days = int(self.testimony_days_var.get().strip())
            if not (0 <= public_days <= 36500):
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid Value",
                "Public testimony days must be an integer between 0 and 36500.",
                parent=self,
            )
            return

        try:
            tolerance_min = int(self.hour_tolerance_var.get().strip())
            if not (0 <= tolerance_min <= 720):
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid Value",
                "Hour tolerance (min) must be an integer between 0 and 720.",
                parent=self,
            )
            return

        try:
            min_keep_seconds = int(self.min_keep_seconds_var.get().strip())
            if not (0 <= min_keep_seconds <= 86400):
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid Value",
                "Minimum keep duration must be a whole number of seconds "
                "between 0 and 86400 (0 disables the cap).",
                parent=self,
            )
            return

        parsed_slots: list[dict[str, object]] = []
        for idx, rw in enumerate(self._slot_rows, start=1):
            raw = {
                "hour": rw.hour_var.get().strip(),
                "alt_hour": rw.alt_var.get().strip(),
                "start": rw.start_var.get().strip(),
                "end": rw.end_var.get().strip(),
            }
            try:
                slot = HourSlot.from_dict(raw)
            except (KeyError, TypeError, ValueError) as exc:
                messagebox.showerror(
                    "Invalid Hour Slot",
                    f"Hour slot row {idx} is invalid:\n{exc}",
                    parent=self,
                )
                return
            parsed_slots.append(slot.to_dict())

        if not parsed_slots:
            messagebox.showerror(
                "Invalid Hour Slots",
                "At least one lecture hour slot is required.",
                parent=self,
            )
            return

        updated = {
            "namer_source_dir": self.source_dir_var.get().strip(),
            "namer_recordings_dir": self.recordings_dir_var.get().strip(),
            "namer_testimony_dir": self.testimony_dir_var.get().strip(),
            "namer_testimony_archive_dir": self.archive_dir_var.get().strip(),
            "namer_testimony_table": self.testimony_table_var.get().strip(),
            "namer_series_table": self.series_table_var.get().strip(),
            "namer_filename_regex": regex_text,
            "namer_testimony_max_seconds": max_sec,
            "namer_testimony_public_days": public_days,
            "namer_min_keep_seconds": min_keep_seconds,
            "namer_hour_slots": parsed_slots,
            "namer_hour_tolerance_min": tolerance_min,
            "namer_autoopen_on_drive_insert": bool(self.autoopen_var.get()),
            "namer_close_on_source_disconnect": bool(
                self.close_on_disconnect_var.get()
            ),
            "recordings_auto_scan": bool(self.auto_scan_var.get()),
            "recordings_auto_refresh": bool(self.auto_refresh_var.get()),
            "recordings_auto_run": bool(self.auto_run_var.get()),
        }
        self.destroy()
        self._on_save(updated)
