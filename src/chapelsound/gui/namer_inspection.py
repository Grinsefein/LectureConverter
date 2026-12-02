"""Tkinter Inspection Pane and Settings Dialog for the Auto Namer workflow."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import logging
import os
from pathlib import Path
import queue
import re
import threading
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
from chapelsound.db import LectureIndexDB
from chapelsound.filename_regex import parse_source_filename, validate_source_regex
from chapelsound.ffmpeg_runner import find_ffmpeg_executable
from chapelsound.gui.loudness_dialog import LoudnessDialog
from chapelsound.fs_utils import eject_path, format_bytes, open_folder_in_file_manager
from chapelsound.gui.tooltip import add_tooltip
from chapelsound.models import AudioMetadata, ConversionOptions
from chapelsound.namer.executor import execute_plan, expire_public_testimonies
from chapelsound.namer.models import (
    ExecutionResult,
    ExpiryResult,
    HourSlot,
    NamerConfig,
    PlannedFile,
    RecordingType,
)
from chapelsound.namer.naming import enforce_protected_name_parts
from chapelsound.namer.planner import (
    ExistingRecordingsIndex,
    apply_edited_lecture_name,
    find_duplicate_targets,
    plan_batch,
    regenerate_batch_paths,
)


def _archive_options_from_settings(settings: dict[str, object]) -> ConversionOptions:
    """Use the main converter's current encoding settings for Auto Namer output."""
    raw_template = settings.get("metadata_template")
    template = (
        AudioMetadata.from_dict(raw_template)
        if isinstance(raw_template, dict)
        else None
    )
    try:
        channels = int(settings.get("channels", 1))
    except (TypeError, ValueError):
        channels = 1
    if channels not in (0, 1, 2):
        channels = 1
    return ConversionOptions(
        source_path=Path("."),
        output_path=None,
        preset_id=str(settings.get("preset_id", "basic")),
        quality=str(settings.get("quality", "4")),
        channels=channels,
        sample_rate=str(settings.get("sample_rate", "source")),
        audio_filter=str(settings.get("audio_filter", "")),
        left_channel_only=bool(settings.get("left_channel_only", False)),
        workers=1,
        ffmpeg_exe=find_ffmpeg_executable() or "ffmpeg",
        output_format=str(settings.get("output_format", "mp3")),
        keep_flac=True,
        flac_compression=str(settings.get("flac_compression", "5")),
        archive_apply_filters=bool(settings.get("archive_apply_filters", False)),
        delete_wav_after_verify=True,
        naming_mode="source",
        metadata_template=template,
        metadata_autofill=bool(settings.get("metadata_autofill", True)),
    )


def _type_display_label(rec_type: RecordingType, delete_unused: bool) -> str:
    if rec_type == "L":
        return "Lecture"
    if rec_type == "S":
        return "Sunday Service"
    if rec_type == "T":
        return "Testimony"
    return "Delete" if delete_unused else "Unused"


def _format_duration(seconds: float | None) -> str:
    """Format a duration in seconds as ``H:MM:SS`` or ``M:SS``."""
    if seconds is None or seconds <= 0:
        return "duration ?"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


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
    """Settings editor for Auto Namer folders, tables, regex, thresholds, and slots."""

    def __init__(
        self,
        parent: tk.Misc,
        settings: dict[str, object],
        on_save: Callable[[dict[str, object]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Auto Namer Settings")
        self.geometry("760x660")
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
            foreground="#555555",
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
            foreground="#225522",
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
            foreground="#555555",
        ).pack(side=tk.LEFT)
        row_idx += 1

        autoopen_chk = ttk.Checkbutton(
            body,
            text="Auto-open Inspection Pane when source folder/drive appears",
            variable=self.autoopen_var,
        )
        autoopen_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(6, 4))
        add_tooltip(
            autoopen_chk,
            "Open the Auto Namer automatically when the configured source drive "
            "or folder becomes available.",
        )
        row_idx += 1

        close_chk = ttk.Checkbutton(
            body,
            text="Close Inspection Pane when the source folder/drive disappears",
            variable=self.close_on_disconnect_var,
        )
        close_chk.grid(row=row_idx, column=0, columnspan=3, sticky=tk.W, pady=(0, 8))
        add_tooltip(
            close_chk,
            "Close the Auto Namer if the source drive is unplugged, so a half-run "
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
        add_tooltip(save_btn, "Validate and save these Auto Namer settings.")

        self.grab_set()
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
        }
        self.destroy()
        self._on_save(updated)


class _InspectionRowWidgets:
    """Tkinter widgets and StringVars placed directly in the shared table grid."""

    def __init__(
        self,
        table_parent: ttk.Frame,
        grid_row: int,
        row_index: int,
        planned: PlannedFile,
        available_series: list[str],
        on_new_name_edited: Callable[[int], None],
        on_new_name_validate: Callable[[int], None],
        on_type_changed: Callable[[int], None],
        on_lecture_meta_changed: Callable[[int, bool], None],
        on_desc_changed: Callable[[int], None],
        on_testimony_changed: Callable[[int, bool], None],
        on_delete_unused_toggled: Callable[[int], None],
        on_edit_changed: Callable[[int], None],
    ) -> None:
        self.row_index = row_index
        self.planned = planned
        self.available_series = available_series
        self._owned_widgets: list[tk.Widget] = []

        # Col 0: Old filename (bounded-width readonly Entry so long names never break layout)
        flags: list[str] = []
        if planned.date_from_mtime:
            flags.append("mtime")
        if planned.hour_uncertain and planned.rec_type == "L":
            flags.append("hour?")

        self.old_cell = ttk.Frame(table_parent)
        self.old_cell.columnconfigure(0, weight=1)
        self.old_cell.grid(row=grid_row, column=0, sticky="ew", padx=(4, 6), pady=3)
        self._owned_widgets.append(self.old_cell)

        self.old_var = tk.StringVar(value=planned.old_name)
        self.old_entry = ttk.Entry(
            self.old_cell,
            textvariable=self.old_var,
            state="readonly",
            width=28,
            style="Warn.TEntry" if flags else "TEntry",
        )
        self.old_entry.grid(row=0, column=0, sticky="ew")
        if flags:
            ttk.Label(
                self.old_cell,
                text=f"[{', '.join(flags)}]",
                foreground="#a05000",
            ).grid(row=0, column=1, padx=(4, 0))

        # Col 1: Editable New filename
        self.new_name_var = tk.StringVar(value=planned.edited_rel_path)
        self.new_name_entry = ttk.Entry(
            table_parent, textvariable=self.new_name_var, width=40
        )
        self.new_name_entry.grid(row=grid_row, column=1, sticky="ew", padx=(0, 6), pady=3)
        self.new_name_entry.bind("<KeyRelease>", lambda _e: on_new_name_edited(row_index))
        self.new_name_entry.bind("<FocusOut>", lambda _e: on_new_name_validate(row_index))
        self.new_name_entry.bind("<Return>", lambda _e: on_new_name_validate(row_index))
        self._owned_widgets.append(self.new_name_entry)

        # Cols 2..5: Unlabeled radio buttons L T S D
        self.type_var = tk.StringVar(value=planned.rec_type)
        for col_offset, code in enumerate(("L", "T", "S", "D"), start=2):
            rb = ttk.Radiobutton(
                table_parent,
                text="",
                value=code,
                variable=self.type_var,
                command=lambda: on_type_changed(row_index),
            )
            rb.grid(row=grid_row, column=col_offset, padx=2, pady=3)
            add_tooltip(
                rb,
                "L = lecture, T = testimony, S = special service, D = unused/delete",
            )
            self._owned_widgets.append(rb)

        # Col 6: Selected type text label
        self.type_text_var = tk.StringVar(
            value=_type_display_label(planned.rec_type, planned.delete_unused)
        )
        self.type_label = ttk.Label(
            table_parent, textvariable=self.type_text_var, width=14, anchor=tk.W
        )
        self.type_label.grid(row=grid_row, column=6, sticky="w", padx=(4, 8), pady=3)
        self._owned_widgets.append(self.type_label)

        # Col 7: Dynamic per-type options frame
        self.options_frame = ttk.Frame(table_parent)
        self.options_frame.grid(row=grid_row, column=7, sticky="ew", padx=(0, 6), pady=3)
        self._owned_widgets.append(self.options_frame)

        # Row divider
        self.details_label = ttk.Label(
            table_parent,
            text="",
            foreground="#666666",
            font=("TkDefaultFont", 8),
        )
        self.details_label.grid(
            row=grid_row + 1,
            column=0,
            columnspan=8,
            sticky="w",
            padx=(6, 6),
            pady=(0, 2),
        )
        self._owned_widgets.append(self.details_label)

        self.separator = ttk.Separator(table_parent, orient=tk.HORIZONTAL)
        self.separator.grid(row=grid_row + 2, column=0, columnspan=8, sticky="ew")
        self._owned_widgets.append(self.separator)

        self.delete_var = tk.BooleanVar(value=planned.delete_unused)
        self.edit_var = tk.BooleanVar(value=planned.needs_editing)
        self.edit_note_var = tk.StringVar(value=planned.edit_note)
        self.cross_week_var = tk.BooleanVar(value=planned.cross_week)
        self.series_var = tk.StringVar(value=planned.series)
        self.desc_var = tk.StringVar(value=planned.description)
        self.testimony_name_var = tk.StringVar(value=planned.testimony_name)
        self.archive_var = tk.BooleanVar(value=planned.archive_immediately)

        self._on_lecture_meta_changed = on_lecture_meta_changed
        self._on_desc_changed = on_desc_changed
        self._on_testimony_changed = on_testimony_changed
        self._on_delete_unused_toggled = on_delete_unused_toggled
        self._on_edit_changed = on_edit_changed

        self.rebuild_options()
        self.update_details()

    def update_details(self) -> None:
        """Refresh the grey metadata line under the row."""
        parts = [
            self.planned.recorded_at.strftime("%Y-%m-%d %H:%M"),
            _format_duration(self.planned.duration_seconds),
            format_bytes(self.planned.size),
        ]
        if self.planned.rec_type == "L":
            parts.append(f"hour {self.planned.hour}")
            parts.append(f"#{self.planned.series_index:02d}")
        if self.planned.needs_editing:
            parts.insert(0, "✎ NEEDS EDIT")
        parts.append(str(self.planned.source_path))
        self.details_label.configure(text="  ·  ".join(parts))

    def destroy(self) -> None:
        for widget in self._owned_widgets:
            widget.destroy()
        self._owned_widgets.clear()

    def set_duplicate_highlight(self, is_dup: bool) -> None:
        self.new_name_entry.configure(style="Duplicate.TEntry" if is_dup else "TEntry")

    def rebuild_options(self) -> None:
        for child in self.options_frame.winfo_children():
            child.destroy()

        rec_type = self.planned.rec_type
        self.type_text_var.set(_type_display_label(rec_type, self.planned.delete_unused))

        if rec_type == "D":
            ttk.Checkbutton(
                self.options_frame,
                text="Delete",
                variable=self.delete_var,
                command=lambda: self._on_delete_unused_toggled(self.row_index),
            ).pack(side=tk.LEFT)
        elif rec_type == "L":
            ttk.Checkbutton(
                self.options_frame,
                text="Cross-week",
                variable=self.cross_week_var,
                command=lambda: self._on_lecture_meta_changed(self.row_index, True),
            ).pack(side=tk.LEFT, padx=(0, 6))

            series_cb = ttk.Combobox(
                self.options_frame,
                textvariable=self.series_var,
                values=self.available_series,
                width=18,
            )
            series_cb.pack(side=tk.LEFT, padx=(0, 6))
            add_tooltip(
                series_cb,
                "Lecture series for this recording. Weeks with more than one "
                "series are never guessed — choose the correct one manually.",
            )
            series_cb.bind(
                "<<ComboboxSelected>>",
                lambda _e: self._on_lecture_meta_changed(self.row_index, True),
            )
            series_cb.bind(
                "<FocusOut>",
                lambda _e: self._on_lecture_meta_changed(self.row_index, True),
            )
            series_cb.bind(
                "<Return>",
                lambda _e: self._on_lecture_meta_changed(self.row_index, True),
            )

            ttk.Label(self.options_frame, text="Desc:").pack(side=tk.LEFT, padx=(0, 3))
            desc_entry = ttk.Entry(
                self.options_frame, textvariable=self.desc_var, width=16
            )
            desc_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            desc_entry.bind(
                "<KeyRelease>", lambda _e: self._on_desc_changed(self.row_index)
            )
        elif rec_type == "S":
            ttk.Label(self.options_frame, text="Desc:").pack(side=tk.LEFT, padx=(0, 3))
            desc_entry = ttk.Entry(
                self.options_frame, textvariable=self.desc_var, width=26
            )
            desc_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            desc_entry.bind(
                "<KeyRelease>", lambda _e: self._on_desc_changed(self.row_index)
            )
        elif rec_type == "T":
            ttk.Label(self.options_frame, text="Name:").pack(side=tk.LEFT, padx=(0, 3))
            name_entry = ttk.Entry(
                self.options_frame, textvariable=self.testimony_name_var, width=16
            )
            name_entry.pack(side=tk.LEFT, padx=(0, 8))
            name_entry.bind(
                "<KeyRelease>",
                lambda _e: self._on_testimony_changed(self.row_index, False),
            )
            archive_chk = ttk.Checkbutton(
                self.options_frame,
                text="Archive immediately",
                variable=self.archive_var,
                command=lambda: self._on_testimony_changed(self.row_index, True),
            )
            archive_chk.pack(side=tk.LEFT)
            add_tooltip(
                archive_chk,
                "Send this testimony straight to the archive instead of the "
                "public folder.",
            )

        edit_chk = ttk.Checkbutton(
            self.options_frame,
            text="Needs edit",
            variable=self.edit_var,
            command=self._save_edit,
        )
        edit_chk.pack(side=tk.LEFT, padx=(8, 0))
        add_tooltip(
            edit_chk,
            "Mark this file for manual editing (for example, a lecture that was "
            "stopped and restarted as two files). Marked files are skipped by the "
            "normal pipeline until the mark is cleared.",
        )
        note_entry = ttk.Entry(
            self.options_frame, textvariable=self.edit_note_var, width=14
        )
        note_entry.pack(side=tk.LEFT, padx=(4, 0))
        add_tooltip(
            note_entry,
            "Optional note, e.g. 'join with REC20260102_103500.wav'.",
        )
        note_entry.bind("<FocusOut>", lambda _e: self._save_edit())
        note_entry.bind("<Return>", lambda _e: self._save_edit())

    def _save_edit(self) -> None:
        self.planned.needs_editing = bool(self.edit_var.get())
        self.planned.edit_note = self.edit_note_var.get().strip()
        self.update_details()
        self._on_edit_changed(self.row_index)


class NamerInspectionDialog(tk.Toplevel):
    """Interactive inspection pane for reviewing and executing an Auto Namer batch."""

    COL_MIN_WIDTHS: tuple[int, ...] = (220, 320, 28, 28, 28, 28, 115, 380)
    COL_WEIGHTS: tuple[int, ...] = (1, 2, 0, 0, 0, 0, 0, 2)

    def __init__(
        self,
        parent: tk.Misc,
        get_settings: Callable[[], dict[str, object]],
        on_save_settings: Callable[[dict[str, object]], None],
        db: LectureIndexDB,
        logger: logging.Logger,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("ChapelSound — Auto Namer Inspection")
        self.geometry("1240x680")
        self.minsize(960, 480)
        self.transient(parent)

        self._get_settings = get_settings
        self._on_save_settings = on_save_settings
        self.db = db
        self.logger = logger
        self._on_close_cb = on_close

        self.rows: list[PlannedFile] = []
        self.row_widgets: list[_InspectionRowWidgets] = []
        self.available_series: list[str] = []
        self.existing_index = ExistingRecordingsIndex()
        self.duplicate_indices: set[int] = set()

        self._exec_queue: queue.Queue[tuple] = queue.Queue()
        self._exec_thread: threading.Thread | None = None
        self._cancel_event = threading.Event()
        self._poll_after_id: str | None = None
        self._source_poll_after_id: str | None = None
        self._source_available = False
        self._is_executing = False
        self._mousewheel_bound = False

        style = ttk.Style(self)
        style.configure("Duplicate.TEntry", fieldbackground="#ffd6d6")
        style.configure("Warn.TEntry", foreground="#a05000")

        self.source_label_var = tk.StringVar(value="Source: (Not configured)")
        self.banner_var = tk.StringVar(value="")
        self.delete_sources_var = tk.BooleanVar(value=False)
        self.archive_after_copy_var = tk.BooleanVar(
            value=bool(self._get_settings().get("namer_archive_after_copy", True))
        )
        self.progress_status_var = tk.StringVar(value="Ready")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._handle_close)
        self.rescan()
        self._schedule_source_poll()

    def _configure_grid_columns(self, frame: ttk.Frame) -> None:
        for col_idx, (min_w, weight) in enumerate(
            zip(self.COL_MIN_WIDTHS, self.COL_WEIGHTS)
        ):
            frame.columnconfigure(col_idx, minsize=min_w, weight=weight)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        # Toolbar
        toolbar = ttk.Frame(outer)
        toolbar.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(toolbar, textvariable=self.source_label_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        self.expire_btn = ttk.Button(
            toolbar,
            text="Expire Public Testimonies",
            command=self._expire_testimonies_now,
        )
        self.expire_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self.settings_btn = ttk.Button(
            toolbar, text="Settings…", command=self._open_settings
        )
        self.settings_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self.rescan_btn = ttk.Button(toolbar, text="Rescan", command=self.rescan)
        self.rescan_btn.pack(side=tk.RIGHT)
        self.levels_btn = ttk.Button(
            toolbar, text="Check Audio Levels…", command=self._check_audio_levels
        )
        self.levels_btn.pack(side=tk.RIGHT, padx=(0, 6))

        add_tooltip(
            self.expire_btn,
            "Preview and then delete public testimonies older than the configured "
            "age. A file is only removed when a verified archive copy exists.",
        )
        add_tooltip(
            self.settings_btn,
            "Configure source/output folders, filename regex, hour slots, and "
            "testimony retention.",
        )
        add_tooltip(
            self.rescan_btn,
            "Re-read the source folder and rebuild the plan without closing this window.",
        )
        add_tooltip(
            self.levels_btn,
            "Measure LUFS and true peak for the planned recordings. Use it to spot "
            "quiet/loud outliers before copying; files are only read.",
        )

        dir_bar = ttk.Frame(outer)
        dir_bar.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(dir_bar, text="Open:").pack(side=tk.LEFT, padx=(0, 6))
        self.open_recordings_btn = ttk.Button(
            dir_bar,
            text="Recordings",
            command=lambda: self._open_named_dir("recordings_dir"),
        )
        self.open_recordings_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.open_testimony_btn = ttk.Button(
            dir_bar,
            text="Testimony",
            command=lambda: self._open_named_dir("testimony_dir"),
        )
        self.open_testimony_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.open_archive_btn = ttk.Button(
            dir_bar,
            text="Testimony Archive",
            command=lambda: self._open_named_dir("testimony_archive_dir"),
        )
        self.open_archive_btn.pack(side=tk.LEFT)
        self.series_btn = ttk.Button(
            dir_bar, text="Manage Series…", command=self._open_series_manager
        )
        self.series_btn.pack(side=tk.RIGHT, padx=(0, 6))
        add_tooltip(
            self.series_btn,
            "Edit week-to-series mappings and cascade series renames across files and tags.",
        )
        self.eject_btn = ttk.Button(
            dir_bar, text="Eject Source", command=self._eject_source
        )
        self.eject_btn.pack(side=tk.RIGHT)
        add_tooltip(
            self.eject_btn,
            "Unmount/eject the source drive after confirming all files are copied.",
        )
        add_tooltip(
            self.open_recordings_btn,
            "Open the root recordings folder where lectures and Sunday services are organised.",
        )
        add_tooltip(
            self.open_testimony_btn,
            "Open the public testimony folder (files expire after the retention period).",
        )
        add_tooltip(
            self.open_archive_btn,
            "Open the permanent testimony archive folder.",
        )

        # Status / warning banner
        self.banner_label = ttk.Label(
            outer,
            textvariable=self.banner_var,
            foreground="#8a4b00",
            wraplength=1160,
        )
        self.banner_label.pack(fill=tk.X, pady=(0, 6))

        # Table container
        table_box = ttk.LabelFrame(outer, text="Planned Recordings", padding=4)
        table_box.pack(fill=tk.BOTH, expand=True)
        table_box.rowconfigure(1, weight=1)
        table_box.columnconfigure(0, weight=1)

        # Fixed, horizontally-synced column header bar
        self.header_canvas = tk.Canvas(table_box, highlightthickness=0, height=28)
        self.header_canvas.grid(row=0, column=0, sticky="ew")
        self.header_frame = ttk.Frame(self.header_canvas, padding=(0, 3))
        self._header_window = self.header_canvas.create_window(
            (0, 0), window=self.header_frame, anchor="nw"
        )
        self._configure_grid_columns(self.header_frame)

        ttk.Label(
            self.header_frame, text="Old name", anchor=tk.W, font=("TkDefaultFont", 9, "bold")
        ).grid(row=0, column=0, sticky="ew", padx=(4, 6))
        ttk.Label(
            self.header_frame, text="New name", anchor=tk.W, font=("TkDefaultFont", 9, "bold")
        ).grid(row=0, column=1, sticky="ew", padx=(0, 6))
        for col_offset, letter in enumerate(("L", "T", "S", "D"), start=2):
            ttk.Label(
                self.header_frame,
                text=letter,
                anchor=tk.CENTER,
                font=("TkDefaultFont", 9, "bold"),
            ).grid(row=0, column=col_offset, padx=2)
        ttk.Label(
            self.header_frame, text="Type", anchor=tk.W, font=("TkDefaultFont", 9, "bold")
        ).grid(row=0, column=6, sticky="ew", padx=(4, 8))
        ttk.Label(
            self.header_frame, text="Options", anchor=tk.W, font=("TkDefaultFont", 9, "bold")
        ).grid(row=0, column=7, sticky="ew", padx=(0, 6))
        ttk.Separator(self.header_frame, orient=tk.HORIZONTAL).grid(
            row=1, column=0, columnspan=8, sticky="ew", pady=(3, 0)
        )

        # Scrollable rows canvas
        self.canvas = tk.Canvas(table_box, highlightthickness=0)
        self.v_scroll = ttk.Scrollbar(
            table_box, orient=tk.VERTICAL, command=self.canvas.yview
        )
        self.h_scroll = ttk.Scrollbar(
            table_box, orient=tk.HORIZONTAL, command=self._on_hscroll
        )
        self.canvas.configure(
            yscrollcommand=self.v_scroll.set, xscrollcommand=self._on_canvas_xscroll
        )
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.v_scroll.grid(row=1, column=1, sticky="ns")
        self.h_scroll.grid(row=2, column=0, sticky="ew")

        self.rows_container = ttk.Frame(self.canvas)
        self._configure_grid_columns(self.rows_container)
        self._canvas_window = self.canvas.create_window(
            (0, 0), window=self.rows_container, anchor="nw"
        )
        self.rows_container.bind("<Configure>", self._on_rows_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_mousewheel)
        self.canvas.bind("<Leave>", self._unbind_mousewheel)

        # Bottom controls (Confirm created on pane construction)
        bottom = ttk.Frame(outer)
        bottom.pack(fill=tk.X, pady=(8, 0))

        ttk.Label(
            bottom,
            text=(
                "Pipeline: 1 Rename (copy + SHA-256)  →  2 Convert (MP3 + FLAC)  →  "
                "3 Verify integrity  →  4 Delete source (optional)"
            ),
            foreground="#555555",
            wraplength=900,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 6))

        self.delete_sources_chk = ttk.Checkbutton(
            bottom,
            text="Delete source files after copying (does not apply to Unused 'D' rows)",
            variable=self.delete_sources_var,
        )
        self.delete_sources_chk.pack(anchor=tk.W)

        self.archive_after_copy_chk = ttk.Checkbutton(
            bottom,
            text="After copy: build verified FLAC + MP3 (removes the copied WAV when both verify)",
            variable=self.archive_after_copy_var,
            command=lambda: self._on_save_settings(
                {"namer_archive_after_copy": bool(self.archive_after_copy_var.get())}
            ),
        )
        self.archive_after_copy_chk.pack(anchor=tk.W)

        prog_row = ttk.Frame(outer)
        prog_row.pack(fill=tk.X, pady=(6, 0))
        self.progress_bar = ttk.Progressbar(
            prog_row, mode="determinate", maximum=100, value=0
        )
        self.progress_bar.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        ttk.Label(prog_row, textvariable=self.progress_status_var, width=28).pack(
            side=tk.LEFT, padx=(0, 10)
        )

        self.close_btn = ttk.Button(
            prog_row, text="Close", command=self._on_close_or_cancel
        )
        self.close_btn.pack(side=tk.RIGHT)
        self.confirm_btn = ttk.Button(
            prog_row, text="Run Pipeline", command=self._on_confirm
        )
        self.confirm_btn.pack(side=tk.RIGHT, padx=(0, 8))

        add_tooltip(
            self.delete_sources_chk,
            "Remove each source file after its copy has been size- and "
            "SHA-256-verified. Unused 'D' rows are never deleted.",
        )
        add_tooltip(
            self.archive_after_copy_chk,
            "After organizing, encode a verified FLAC master plus MP3 for every "
            "copied WAV and remove the copied WAV once both pass verification.",
        )
        add_tooltip(
            self.confirm_btn,
            "Run the pipeline: rename (copy + verify), convert to MP3 + FLAC, "
            "verify integrity, then delete sources if enabled.",
        )

    def _on_hscroll(self, *args: object) -> None:
        self.canvas.xview(*args)
        self.header_canvas.xview(*args)

    def _on_canvas_xscroll(self, first: str, last: str) -> None:
        self.h_scroll.set(first, last)
        self.header_canvas.xview_moveto(float(first))

    def _sync_header_columns(self) -> None:
        if not self.winfo_exists():
            return
        rows_w = max(
            self.canvas.winfo_width(),
            self.rows_container.winfo_reqwidth(),
            sum(self.COL_MIN_WIDTHS),
        )
        if self.row_widgets:
            for col_idx in range(len(self.COL_MIN_WIDTHS)):
                bbox = self.rows_container.grid_bbox(col_idx, 0)
                col_w = bbox[2] if bbox else 0
                if col_w > 0:
                    self.header_frame.columnconfigure(col_idx, minsize=col_w, weight=0)
        else:
            self._configure_grid_columns(self.header_frame)

        hdr_h = max(26, self.header_frame.winfo_reqheight())
        self.header_canvas.configure(height=hdr_h, scrollregion=(0, 0, rows_w, hdr_h))
        self.header_canvas.itemconfigure(self._header_window, width=rows_w)

    def _on_rows_configure(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._sync_header_columns()

    def _on_canvas_configure(self, event: tk.Event) -> None:
        min_width = max(sum(self.COL_MIN_WIDTHS), self.rows_container.winfo_reqwidth())
        target_width = max(event.width, min_width)
        self.canvas.itemconfigure(self._canvas_window, width=target_width)
        self.after_idle(self._sync_header_columns)

    def _bind_mousewheel(self, _event: tk.Event) -> None:
        if self._mousewheel_bound:
            return
        self._mousewheel_bound = True
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind_all("<Button-4>", self._on_mousewheel)
        self.canvas.bind_all("<Button-5>", self._on_mousewheel)

    def _unbind_mousewheel(self, _event: tk.Event) -> None:
        if not self._mousewheel_bound:
            return
        self._mousewheel_bound = False
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_mousewheel(self, event: tk.Event) -> None:
        if getattr(event, "num", None) == 4:
            self.canvas.yview_scroll(-1, "units")
        elif getattr(event, "num", None) == 5:
            self.canvas.yview_scroll(1, "units")
        elif getattr(event, "delta", 0):
            step = -1 if event.delta > 0 else 1
            self.canvas.yview_scroll(step, "units")

    def _current_config(self) -> NamerConfig:
        return NamerConfig.from_settings(self._get_settings())

    def _open_named_dir(self, attr: str) -> None:
        config = self._current_config()
        path = getattr(config, attr, None)
        if path is None:
            messagebox.showinfo(
                "Folder Not Configured",
                "Set this folder in Auto Namer Settings… first.",
                parent=self,
            )
            return
        if not path.is_dir():
            messagebox.showinfo(
                "Folder Unavailable",
                f"This folder is not available right now:\n{path}",
                parent=self,
            )
            return
        try:
            open_folder_in_file_manager(path)
        except Exception as exc:
            messagebox.showerror(
                "Could Not Open Folder", f"Could not open {path}:\n{exc}", parent=self
            )

    def _open_series_manager(self) -> None:
        from chapelsound.gui.series_manager import SeriesManagerDialog

        self._series_dialog = SeriesManagerDialog(
            self,
            self.db,
            self._current_config(),
            self.logger,
            on_changed=self.rescan,
        )
        self._series_dialog.grab_set()

    def _eject_source(self) -> None:
        if self._is_executing:
            messagebox.showinfo(
                "Operation In Progress",
                "Wait for the current copy/verify operation to finish before ejecting.",
                parent=self,
            )
            return
        config = self._current_config()
        if config.source_dir is None:
            messagebox.showinfo(
                "Source Not Configured",
                "Set a source folder in Auto Namer Settings… first.",
                parent=self,
            )
            return
        if not messagebox.askyesno(
            "Eject Source",
            f"Unmount/eject the drive containing:\n{config.source_dir}\n\nContinue?",
            parent=self,
        ):
            return
        ok, message = eject_path(config.source_dir)
        if ok:
            messagebox.showinfo("Source Ejected", message, parent=self)
        else:
            messagebox.showerror("Could Not Eject", message, parent=self)

    def _schedule_source_poll(self) -> None:
        if not self.winfo_exists():
            return
        self._source_poll_after_id = self.after(3000, self._poll_source_availability)

    def _poll_source_availability(self) -> None:
        self._source_poll_after_id = None
        if not self.winfo_exists():
            return

        config = self._current_config()
        available = config.source_dir is not None and config.source_dir.is_dir()
        was_available = self._source_available
        self._source_available = available

        if was_available and not available:
            self.logger.warning(
                "Auto Namer source directory disappeared: %s", config.source_dir
            )
            if config.close_on_source_disconnect and not self._is_executing:
                messagebox.showwarning(
                    "Source Disconnected",
                    "The source folder or drive is no longer available. "
                    "Closing the Auto Namer.",
                    parent=self,
                )
                self._handle_close()
                return
            self._refresh_banner_warnings(
                "Source folder/drive is no longer available."
            )
        elif available and not was_available:
            self._refresh_banner_warnings()

        self._update_confirm_state()
        self._schedule_source_poll()

    def rescan(self) -> None:
        if self._is_executing:
            return

        config = self._current_config()
        src_display = str(config.source_dir) if config.source_dir else "(Not configured)"
        self.source_label_var.set(f"Source: {src_display}")
        self._source_available = (
            config.source_dir is not None and config.source_dir.is_dir()
        )

        for rw in self.row_widgets:
            rw.destroy()
        self.row_widgets.clear()
        self.rows.clear()

        if config.source_dir is None or not config.source_dir.is_dir():
            self.banner_var.set(
                "Source folder is not configured or not currently available. "
                "Open Settings… to select a source folder."
            )
            self._update_confirm_state()
            self.after_idle(self._sync_header_columns)
            return

        unused_keys = self.db.list_namer_unused_keys()
        rows, available_series, existing_index = plan_batch(
            config,
            unused_keys=unused_keys,
            logger=self.logger,
            sep=os.sep,
            db=self.db,
        )
        self.rows = rows
        self.available_series = available_series
        self.existing_index = existing_index

        if not self.rows:
            self.banner_var.set("No audio files found in the configured source folder.")
            self._update_confirm_state()
            self.after_idle(self._sync_header_columns)
            return

        for idx, planned in enumerate(self.rows):
            rw = _InspectionRowWidgets(
                self.rows_container,
                idx * 3,
                idx,
                planned,
                self.available_series,
                on_new_name_edited=self._on_new_name_edited,
                on_new_name_validate=self._on_new_name_validate,
                on_type_changed=self._on_type_changed,
                on_lecture_meta_changed=self._on_lecture_meta_changed,
                on_desc_changed=self._on_desc_changed,
                on_testimony_changed=self._on_testimony_changed,
                on_delete_unused_toggled=self._on_delete_unused_toggled,
                on_edit_changed=self._on_edit_changed,
            )
            self.row_widgets.append(rw)

        self._refresh_banner_warnings()
        self._refresh_duplicate_highlights()
        self.progress_bar.configure(value=0)
        self.progress_status_var.set(f"{len(self.rows)} file(s) scanned")
        self.after_idle(self._sync_header_columns)

    def _refresh_banner_warnings(self, extra_message: str = "") -> None:
        notes: list[str] = []
        if extra_message:
            notes.append(extra_message)
        if self.duplicate_indices:
            notes.append(
                "Duplicate destination paths highlighted — resolve them before Confirm."
            )
        mtime_count = sum(1 for r in self.rows if r.date_from_mtime)
        if mtime_count:
            notes.append(
                f"{mtime_count} file(s) did not match filename pattern (mtime fallback)."
            )
        uncertain_count = sum(
            1 for r in self.rows if r.rec_type == "L" and r.hour_uncertain
        )
        if uncertain_count:
            notes.append(f"{uncertain_count} lecture(s) have uncertain hour assignment.")
        ambiguous_series = sum(
            1
            for r in self.rows
            if r.rec_type == "L" and "choose the series manually" in r.status_note
        )
        if ambiguous_series:
            notes.append(
                f"{ambiguous_series} lecture(s) are in a week with multiple series — "
                "choose the series in the row dropdown."
            )
        edit_count = sum(1 for r in self.rows if r.needs_editing)
        if edit_count:
            notes.append(
                f"{edit_count} file(s) marked for editing — they will be skipped."
            )
        self.banner_var.set("  |  ".join(notes))

    def _refresh_duplicate_highlights(self) -> None:
        config = self._current_config()
        self.duplicate_indices = find_duplicate_targets(self.rows, config)
        for idx, rw in enumerate(self.row_widgets):
            rw.set_duplicate_highlight(idx in self.duplicate_indices)
        self._update_confirm_state()

    def _update_confirm_state(self) -> None:
        can_confirm = (
            not self._is_executing
            and bool(self.rows)
            and not self.duplicate_indices
            and self._source_available
        )
        self.confirm_btn.configure(state=tk.NORMAL if can_confirm else tk.DISABLED)

    def _sync_row_entries_from_model(self) -> None:
        for rw in self.row_widgets:
            if rw.new_name_var.get() != rw.planned.edited_rel_path:
                rw.new_name_var.set(rw.planned.edited_rel_path)

    def _on_new_name_edited(self, idx: int) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        row.edited_rel_path = rw.new_name_var.get()
        self._refresh_duplicate_highlights()
        self._refresh_banner_warnings()

    def _on_new_name_validate(self, idx: int) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        corrected, reverted, msg = enforce_protected_name_parts(
            rw.new_name_var.get(), row, sep=os.sep
        )
        row.edited_rel_path = corrected
        if rw.new_name_var.get() != corrected:
            rw.new_name_var.set(corrected)
        if apply_edited_lecture_name(self.rows, row, corrected, sep=os.sep):
            self._sync_row_entries_from_model()
            if row.rec_type == "L":
                rw.desc_var.set(row.description)
            for widgets in self.row_widgets:
                widgets.update_details()
        self._refresh_duplicate_highlights()
        self._refresh_banner_warnings(extra_message=msg if reverted else "")

    def _on_type_changed(self, idx: int) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        new_type = rw.type_var.get()
        if new_type not in ("L", "S", "T", "D"):
            return
        row.rec_type = new_type  # type: ignore[assignment]
        regenerate_batch_paths(
            self.rows,
            row,
            self._current_config(),
            self.existing_index,
            recompute_indices_and_hours=True,
            sep=os.sep,
        )
        rw.rebuild_options()
        self._sync_row_entries_from_model()
        self._refresh_duplicate_highlights()
        self._refresh_banner_warnings()

    def _on_lecture_meta_changed(self, idx: int, recompute: bool) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        row.cross_week = bool(rw.cross_week_var.get())
        row.series = rw.series_var.get().strip() or "UnknownSeries"
        regenerate_batch_paths(
            self.rows,
            row,
            self._current_config(),
            self.existing_index,
            recompute_indices_and_hours=recompute,
            sep=os.sep,
        )
        self._sync_row_entries_from_model()
        self._refresh_duplicate_highlights()
        self._refresh_banner_warnings()

    def _on_desc_changed(self, idx: int) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        row.description = rw.desc_var.get()
        regenerate_batch_paths(
            self.rows,
            row,
            self._current_config(),
            self.existing_index,
            recompute_indices_and_hours=False,
            sep=os.sep,
        )
        self._sync_row_entries_from_model()
        self._refresh_duplicate_highlights()
        self._refresh_banner_warnings()

    def _on_testimony_changed(self, idx: int, archive_toggled: bool) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        row.testimony_name = rw.testimony_name_var.get()
        row.archive_immediately = bool(rw.archive_var.get())
        if not archive_toggled:
            regenerate_batch_paths(
                self.rows,
                row,
                self._current_config(),
                self.existing_index,
                recompute_indices_and_hours=True,
                sep=os.sep,
            )
            self._sync_row_entries_from_model()
        self._refresh_duplicate_highlights()
        self._refresh_banner_warnings()

    def _on_delete_unused_toggled(self, idx: int) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        row.delete_unused = bool(rw.delete_var.get())
        rw.type_text_var.set(_type_display_label(row.rec_type, row.delete_unused))

    def _on_edit_changed(self, idx: int) -> None:
        row = self.rows[idx]
        rw = self.row_widgets[idx]
        row.needs_editing = bool(rw.edit_var.get())
        row.edit_note = rw.edit_note_var.get().strip()
        if row.needs_editing:
            self.db.upsert_namer_edit(
                row.source_key, str(row.source_path), row.edit_note
            )
        else:
            self.db.remove_namer_edit(row.source_key)
        self._refresh_banner_warnings()

    def _validate_all_rows_before_confirm(self) -> list[str]:
        reverted_msgs: list[str] = []
        pending: list[tuple[PlannedFile, _InspectionRowWidgets, str, bool, str]] = []
        for idx in range(len(self.rows)):
            row = self.rows[idx]
            rw = self.row_widgets[idx]
            note = rw.edit_note_var.get().strip()
            needs_edit = bool(rw.edit_var.get())
            if (needs_edit, note) != (row.needs_editing, row.edit_note):
                # Persist a note the user typed but did not commit with Return.
                self._on_edit_changed(idx)
            corrected, reverted, msg = enforce_protected_name_parts(
                rw.new_name_var.get(), row, sep=os.sep
            )
            if rw.new_name_var.get() != corrected:
                rw.new_name_var.set(corrected)
            # Only a name that differs from the generated name is an explicit
            # user edit. Rows renumbered by a previous edit must not overwrite
            # that renumbering with their stale on-screen value.
            explicit = corrected != row.generated_rel_path
            pending.append((row, rw, corrected, explicit, row.generated_rel_path))
            if reverted and msg:
                reverted_msgs.append(msg)

        for row, rw, corrected, explicit, original_generated in pending:
            if explicit:
                row.edited_rel_path = corrected
                if apply_edited_lecture_name(self.rows, row, corrected, sep=os.sep):
                    if row.rec_type == "L":
                        rw.desc_var.set(row.description)
            elif row.generated_rel_path == original_generated:
                row.edited_rel_path = corrected
            # Otherwise the row was renumbered by an earlier edit, and its
            # generated/edited paths were already updated together.
        self._sync_row_entries_from_model()
        for widgets in self.row_widgets:
            widgets.update_details()
        self._refresh_duplicate_highlights()
        return reverted_msgs

    def _validate_required_destinations(self, config: NamerConfig) -> str | None:
        needs_rec = any(
            r.rec_type in ("L", "S") and not r.needs_editing for r in self.rows
        )
        needs_pub_t = any(
            r.rec_type == "T"
            and not r.archive_immediately
            and not r.needs_editing
            for r in self.rows
        )
        needs_arch_t = any(
            r.rec_type == "T" and not r.needs_editing for r in self.rows
        )

        missing: list[str] = []
        if needs_rec and config.recordings_dir is None:
            missing.append("Recordings Folder")
        if needs_pub_t and config.testimony_dir is None:
            missing.append("Public Testimony Folder")
        if needs_arch_t and config.testimony_archive_dir is None:
            missing.append("Testimony Archive Folder")
        if missing:
            return (
                "Please configure the following folder(s) in Auto Namer Settings before confirming:\n- "
                + "\n- ".join(missing)
            )
        return None

    def _on_confirm(self) -> None:
        if self._is_executing or not self.rows:
            return

        reverted = self._validate_all_rows_before_confirm()
        if reverted:
            self._refresh_banner_warnings(reverted[0])
        if self.duplicate_indices:
            messagebox.showwarning(
                "Duplicate Target Names",
                "Two or more rows resolve to the same destination path. "
                "Please resolve the highlighted duplicates first.",
                parent=self,
            )
            return

        config = self._current_config()
        missing_err = self._validate_required_destinations(config)
        if missing_err:
            messagebox.showerror("Missing Configuration", missing_err, parent=self)
            return

        delete_sources = bool(self.delete_sources_var.get())
        delete_d_count = sum(
            1 for r in self.rows if r.rec_type == "D" and r.delete_unused
        )
        if delete_sources or delete_d_count:
            parts: list[str] = [
                (
                    "Pipeline: 1) Rename (copy + SHA-256 verify)  "
                    "2) Convert to MP3 + FLAC  3) Verify integrity  "
                    "4) Delete source (if enabled)."
                )
            ]
            if delete_sources:
                parts.append(
                    "Source files for copied L/S/T rows will be deleted AFTER copy & SHA-256 verification."
                )
            if delete_d_count:
                parts.append(
                    f"{delete_d_count} 'D' file(s) marked Delete will be permanently deleted."
                )
            if not messagebox.askyesno(
                "Run Auto Namer Pipeline",
                "\n\n".join(parts) + "\n\nContinue?",
                parent=self,
            ):
                return

        self._set_executing(True)
        self._cancel_event.clear()
        self.progress_bar.configure(value=0)
        self.progress_status_var.set("Starting…")

        rows_snapshot = list(self.rows)
        self._exec_thread = threading.Thread(
            target=self._run_execute_worker,
            args=(rows_snapshot, config, delete_sources),
            daemon=True,
        )
        self._exec_thread.start()
        self._poll_after_id = self.after(100, self._poll_exec_queue)

    def _set_executing(self, running: bool) -> None:
        self._is_executing = running
        state = tk.DISABLED if running else tk.NORMAL
        self.rescan_btn.configure(state=state)
        self.settings_btn.configure(state=state)
        self.expire_btn.configure(state=state)
        self.delete_sources_chk.configure(state=state)
        self.archive_after_copy_chk.configure(state=state)
        self.close_btn.configure(text="Cancel" if running else "Close", state=tk.NORMAL)
        self._update_confirm_state()

    def _on_close_or_cancel(self) -> None:
        if self._is_executing:
            self._cancel_event.set()
            self.close_btn.configure(state=tk.DISABLED)
            self.progress_status_var.set("Cancelling…")
            return
        self._handle_close()

    def _run_execute_worker(
        self,
        rows: list[PlannedFile],
        config: NamerConfig,
        delete_sources: bool,
    ) -> None:
        def _progress(done: int, total: int, label: str) -> None:
            self._exec_queue.put(("progress", done, total, label))

        archive_options: ConversionOptions | None = None
        if self.archive_after_copy_var.get() and config.archive_after_copy:
            archive_options = _archive_options_from_settings(self._get_settings())

        result = execute_plan(
            rows,
            config,
            delete_copied_sources=delete_sources,
            db=self.db,
            cancel_event=self._cancel_event,
            progress_callback=_progress,
            logger=self.logger,
            archive_options=archive_options,
        )
        self._exec_queue.put(("done", result))

    def _poll_exec_queue(self) -> None:
        self._poll_after_id = None
        done_result: ExecutionResult | None = None

        while True:
            try:
                msg = self._exec_queue.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if kind == "progress":
                done, total, label = msg[1], msg[2], msg[3]
                pct = (done / total * 100.0) if total > 0 else 0.0
                self.progress_bar.configure(value=pct)
                self.progress_status_var.set(f"{done}/{total}: {label}")
            elif kind == "done":
                done_result = msg[1]

        if done_result is not None:
            self._set_executing(False)
            self.progress_bar.configure(value=100)
            self._show_execution_summary(done_result)
            self.rescan()
            return

        if self._is_executing:
            self._poll_after_id = self.after(100, self._poll_exec_queue)

    def _show_execution_summary(self, result: ExecutionResult) -> None:
        edit_skipped = sum(
            1 for o in result.outcomes if o.action == "needs_editing"
        )
        lines = [
            f"Copied & verified: {result.copied_count}",
            f"Source files deleted: {result.deleted_count}",
            f"Marked Unused: {result.unused_count}",
            f"Skipped (needs editing): {edit_skipped}",
            f"Errors: {result.error_count}",
        ]
        if result.cancelled:
            lines.append("Status: Cancelled by user")

        failed = [o for o in result.outcomes if o.action == "failed"]
        if failed:
            lines.append("")
            lines.append("Failures:")
            for item in failed[:8]:
                lines.append(f"- {item.source_path.name}: {item.error}")
            if len(failed) > 8:
                lines.append(f"… and {len(failed) - 8} more (see logs).")
            messagebox.showwarning(
                "Auto Namer Completed with Errors",
                "\n".join(lines),
                parent=self,
            )
        else:
            messagebox.showinfo(
                "Auto Namer Complete",
                "\n".join(lines),
                parent=self,
            )

    def _open_settings(self) -> None:
        if self._is_executing:
            return

        def _on_saved(updated: dict[str, object]) -> None:
            self._on_save_settings(updated)
            self.rescan()

        NamerSettingsDialog(self, self._get_settings(), _on_saved)

    def _check_audio_levels(self) -> None:
        paths = [row.source_path for row in self.rows if row.rec_type != "D"]
        if not paths:
            paths = [row.source_path for row in self.rows]
        if not paths:
            messagebox.showinfo(
                "No Recordings",
                "The plan is empty. Rescan the source folder first.",
                parent=self,
            )
            return
        settings = self._get_settings()
        try:
            target = float(settings.get("loudness_target_lufs", -16.0))
        except (TypeError, ValueError):
            target = -16.0
        try:
            tolerance = float(settings.get("loudness_tolerance_lu", 3.0))
        except (TypeError, ValueError):
            tolerance = 3.0
        LoudnessDialog(
            self,
            paths,
            find_ffmpeg_executable() or "ffmpeg",
            target_lufs=target,
            tolerance_lu=tolerance,
            logger=self.logger,
        )

    def _expire_testimonies_now(self) -> None:
        if self._is_executing:
            return
        config = self._current_config()
        if config.testimony_dir is None or config.testimony_archive_dir is None:
            messagebox.showinfo(
                "Testimony Folders Not Configured",
                "Configure both Public Testimony Folder and Testimony Archive Folder in Settings… first.",
                parent=self,
            )
            return
        preview = expire_public_testimonies(
            config.testimony_dir,
            config.testimony_archive_dir,
            config.testimony_public_days,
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
                parent=self,
            ):
                return
        res: ExpiryResult = expire_public_testimonies(
            config.testimony_dir,
            config.testimony_archive_dir,
            config.testimony_public_days,
            logger=self.logger,
            db=self.db,
        )
        msg = (
            f"Expired deleted: {len(res.deleted_files)}\n"
            f"Skipped (no archive copy): {len(res.skipped_no_archive)}\n"
            f"Errors: {len(res.errors)}"
        )
        messagebox.showinfo("Public Testimony Expiry", msg, parent=self)

    def _handle_close(self) -> None:
        if self._is_executing:
            if not messagebox.askyesno(
                "Operation Running",
                "Auto Namer is copying files. Cancel the operation?",
                parent=self,
            ):
                return
            self._cancel_event.set()
            if self._exec_thread and self._exec_thread.is_alive():
                self._exec_thread.join(timeout=3.0)

        if self._poll_after_id is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._poll_after_id)
            self._poll_after_id = None

        if self._source_poll_after_id is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._source_poll_after_id)
            self._source_poll_after_id = None

        self._unbind_mousewheel(None)  # type: ignore[arg-type]
        if self._on_close_cb is not None:
            self._on_close_cb()
        self.destroy()
