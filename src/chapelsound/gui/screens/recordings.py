"""Recordings screen: the review-first home of the application."""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from chapelsound.gui.namer_workspace import NamerWorkspace
from chapelsound.namer.models import ExecutionResult, NamerConfig


class RecordingsScreenMixin:
    def _build_recordings_screen(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(4, weight=1)

        self._recordings_new_files_count = 0
        self.recordings_status_var = tk.StringVar(value="Not configured")
        self.recordings_scan_info_var = tk.StringVar(value="No scan yet")
        self.recordings_setup_summary_var = tk.StringVar(value="")
        self.recordings_plan_summary_var = tk.StringVar(
            value="No planned files yet."
        )
        self.recordings_result_var = tk.StringVar(value="")

        header = ttk.Frame(parent)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(header, text="Recordings").pack(side=tk.LEFT)
        ttk.Label(
            header, textvariable=self.recordings_status_var
        ).pack(side=tk.LEFT, padx=(12, 0))
        ttk.Label(
            header, textvariable=self.recordings_scan_info_var
        ).pack(side=tk.LEFT, padx=(12, 0))

        ttk.Button(
            header,
            text="Change source…",
            command=self._choose_recordings_source,
        ).pack(side=tk.RIGHT)
        ttk.Button(
            header,
            text="Open source folder",
            command=lambda: self._open_namer_dir("source_dir"),
        ).pack(side=tk.RIGHT, padx=(0, 6))

        self.recordings_setup_card = ttk.LabelFrame(
            parent, text="Recording folders setup", padding=8
        )
        self.recordings_setup_card.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self.recordings_setup_card.columnconfigure(0, weight=1)
        ttk.Label(
            self.recordings_setup_card,
            text=(
                "Choose your recorder source folder and destination folders before "
                "running the pipeline. Incoming recordings scan automatically once configured."
            ),
            wraplength=900,
            justify=tk.LEFT,
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))
        ttk.Label(
            self.recordings_setup_card,
            textvariable=self.recordings_setup_summary_var,
            justify=tk.LEFT,
        ).grid(row=1, column=0, sticky="w", pady=(0, 6))
        setup_btns = ttk.Frame(self.recordings_setup_card)
        setup_btns.grid(row=2, column=0, sticky="w")
        ttk.Button(
            setup_btns,
            text="Set up recording folders…",
            command=self._open_namer_settings,
        ).pack(side=tk.LEFT)
        ttk.Button(
            setup_btns,
            text="Open full settings",
            command=lambda: self._select_section("settings"),
        ).pack(side=tk.LEFT, padx=(8, 0))

        summary_row = ttk.Frame(parent)
        summary_row.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(
            summary_row,
            textvariable=self.recordings_plan_summary_var,
            wraplength=960,
            justify=tk.LEFT,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.recordings_result_card = ttk.LabelFrame(
            parent, text="Last pipeline result", padding=6
        )
        self.recordings_result_card.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        self.recordings_result_card.columnconfigure(0, weight=1)
        ttk.Label(
            self.recordings_result_card,
            textvariable=self.recordings_result_var,
            justify=tk.LEFT,
        ).grid(row=0, column=0, sticky="w")
        result_btns = ttk.Frame(self.recordings_result_card)
        result_btns.grid(row=0, column=1, sticky="e")
        ttk.Button(
            result_btns,
            text="Open recordings folder",
            command=lambda: self._open_namer_dir("recordings_dir"),
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            result_btns,
            text="Open archive",
            command=lambda: self._open_namer_dir("testimony_archive_dir"),
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            result_btns,
            text="Show log",
            command=lambda: self._set_log_dock_visible(True),
        ).pack(side=tk.LEFT)
        self.recordings_result_card.grid_remove()

        self.namer_workspace = NamerWorkspace(
            parent,
            get_settings=lambda: self.settings,
            on_save_settings=self._update_namer_settings,
            db=self.db,
            logger=self.logger,
            on_plan_ready=self._on_recordings_plan_ready,
            on_result=self._on_recordings_pipeline_result,
            jobs=getattr(self, "jobs", None),
            manage_source_poll=False,
        )
        self.namer_workspace.grid(row=4, column=0, sticky="nsew")
        self._refresh_recordings_cards()

    def _choose_recordings_source(self) -> None:
        current = str(self.settings.get("namer_source_dir", "") or "").strip()
        initial = current or str(Path.home())
        chosen = filedialog.askdirectory(
            parent=self.root,
            title="Select Recordings Source Folder",
            initialdir=initial,
        )
        if not chosen:
            return
        self._update_namer_settings({"namer_source_dir": chosen})
        if self.namer_workspace is not None:
            self.namer_workspace.rescan()

    def _refresh_recordings_cards(self) -> None:
        cfg = NamerConfig.from_settings(self.settings)
        if cfg.source_dir is None:
            self.recordings_status_var.set("Not configured")
        elif cfg.source_dir.is_dir():
            self.recordings_status_var.set("Drive ready")
        else:
            self.recordings_status_var.set("No source detected")

        missing_setup = cfg.source_dir is None or cfg.recordings_dir is None
        if missing_setup:
            self.recordings_setup_summary_var.set(
                f"Source: {cfg.source_dir or '(not set)'}  |  "
                f"Recordings: {cfg.recordings_dir or '(not set)'}  |  "
                f"Testimony: {cfg.testimony_dir or '(not set)'}  |  "
                f"Archive: {cfg.testimony_archive_dir or '(not set)'}"
            )
            self.recordings_setup_card.grid()
        else:
            self.recordings_setup_card.grid_remove()

        workspace = self.namer_workspace
        if workspace is None:
            return
        scan_time, count = workspace.last_scan_summary()
        scan_parts: list[str] = []
        if scan_time:
            scan_parts.append(f"Last scan: {scan_time} ({count} file(s))")
        if self._recordings_new_files_count > 0:
            scan_parts.append(
                f"{self._recordings_new_files_count} source update(s) since last plan"
            )
        self.recordings_scan_info_var.set(
            "  ·  ".join(scan_parts) if scan_parts else "No scan yet"
        )

        rows = workspace.rows
        if not rows:
            self.recordings_plan_summary_var.set("No planned files yet.")
            return
        lectures = sum(1 for r in rows if r.rec_type == "L")
        sunday = sum(1 for r in rows if r.rec_type == "S")
        testimony = sum(1 for r in rows if r.rec_type == "T")
        unused = sum(1 for r in rows if r.rec_type == "D")
        needs_edit = sum(1 for r in rows if r.needs_editing)
        outputs = sum(
            1
            for r in rows
            if r.rec_type in ("L", "S", "T") and not r.needs_editing
        )
        self.recordings_plan_summary_var.set(
            f"Lectures: {lectures}  ·  Sunday services: {sunday}  ·  "
            f"Testimonies: {testimony}  ·  Unused: {unused}  ·  "
            f"Needs edit: {needs_edit}  |  Total: {len(rows)} file(s) → {outputs} output(s)"
        )

    def _on_recordings_pipeline_result(self, result: ExecutionResult) -> None:
        status = "Cancelled" if result.cancelled else "Completed"
        self.recordings_result_var.set(
            f"{status}: {result.copied_count} copied & verified, "
            f"{result.deleted_count} deleted, {result.error_count} error(s)."
        )
        self.recordings_result_card.grid()

    def _select_recordings(self) -> None:
        self._select_section("recordings")
