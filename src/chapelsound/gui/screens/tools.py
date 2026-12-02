"""Tools screen: one home for utilities and manual conversion."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


class ToolsScreenMixin:
    def _build_tools_screen(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1)
        parent.rowconfigure(0, weight=0)

        header = ttk.Frame(parent)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(header, text="Tools").pack(side=tk.LEFT)
        ttk.Label(
            header,
            text="Utilities that are not part of the weekly recordings pipeline.",
        ).pack(side=tk.LEFT, padx=(12, 0))

        cards = (
            (
                "Manual conversion",
                "Convert individual files or whole folders without the Auto Namer.",
                self._open_manual_conversion,
                "Manual conversion…",
            ),
            (
                "Recording settings",
                "Source and destination folders, filename parsing, hour slots and retention.",
                self._open_namer_settings,
                "Recording settings…",
            ),
            (
                "Series manager",
                "Edit week-to-series mappings and cascade series renames.",
                self._open_series_manager,
                "Manage series…",
            ),
            (
                "Audio content checker",
                "Measure integrated loudness and true peak. Files are only read.",
                self._open_loudness_checker,
                "Check audio levels…",
            ),
            (
                "Metadata & sets",
                "Edit MP3 tags, album sets and terms for existing files.",
                self._open_metadata_editor,
                "Edit metadata…",
            ),
            (
                "Transcription",
                "Configure whisper.cpp or an API backend for lecture transcripts.",
                self._open_transcription_settings,
                "Transcription settings…",
            ),
            (
                "Testimony retention",
                "Delete expired public testimonies once an archive copy verifies.",
                lambda: self._expire_namer_testimonies_now(silent=False),
                "Expire testimonies…",
            ),
            (
                "Background monitor",
                "Check the main source folder now or adjust background monitoring.",
                self._check_source_now,
                "Check source folder now",
            ),
            (
                "Logs and help",
                "Open the log folder, the user manual or the shortcut list.",
                self._open_logs_dir,
                "Open logs folder",
            ),
        )

        for index, (title, description, command, button_text) in enumerate(cards):
            row = 1 + index // 2
            column = index % 2
            self._build_tool_card(
                parent, row, column, title, description, command, button_text
            )

    def _build_tool_card(
        self,
        parent: ttk.Frame,
        row: int,
        column: int,
        title: str,
        description: str,
        command: object,
        button_text: str,
    ) -> None:
        card = ttk.LabelFrame(parent, text=title, padding=10)
        card.grid(
            row=row,
            column=column,
            sticky="nsew",
            padx=(0, 8) if column == 0 else (8, 0),
            pady=(0, 8),
        )
        card.columnconfigure(0, weight=1)
        ttk.Label(card, text=description, wraplength=360).grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )
        ttk.Button(card, text=button_text, command=command).grid(
            row=1, column=0, sticky="w"
        )
