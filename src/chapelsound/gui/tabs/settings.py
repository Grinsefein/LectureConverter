"""Settings tab for the ChapelSound main window."""

from __future__ import annotations

import contextlib
import tkinter as tk
from tkinter import ttk

from chapelsound.gui.theme import (
    apply_theme,
    available_theme_names,
    sv_ttk_available,
)
from chapelsound.gui.tooltip import add_tooltip


class SettingsTabMixin:
    def _build_settings_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)

        appearance = ttk.LabelFrame(parent, text="Appearance", padding=12)
        appearance.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        appearance.columnconfigure(1, weight=1)

        ttk.Label(appearance, text="Theme:").grid(
            row=0, column=0, sticky="w", padx=(0, 10)
        )
        self.theme_combo = ttk.Combobox(
            appearance,
            textvariable=self.theme_var,
            values=list(available_theme_names()),
            state="readonly",
            width=14,
        )
        self.theme_combo.grid(row=0, column=1, sticky="w")
        self.theme_combo.bind("<<ComboboxSelected>>", self._on_theme_changed)
        add_tooltip(
            self.theme_combo,
            "Switch between the built-in light look and sv-ttk dark mode.",
        )

        self.theme_hint_var = tk.StringVar(
            value=""
            if sv_ttk_available()
            else "Install the optional 'theme' extra for dark mode: "
            "pip install chapelsound[theme]"
        )
        if self.theme_hint_var.get():
            ttk.Label(
                appearance,
                textvariable=self.theme_hint_var,
                style="Hint.TLabel",
                wraplength=560,
            ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self.show_sha_chk = ttk.Checkbutton(
            appearance,
            text="Show SHA-256 column in the Library",
            variable=self.show_sha_var,
            command=self._on_show_sha_changed,
        )
        self.show_sha_chk.grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
        add_tooltip(
            self.show_sha_chk,
            "Show the technical SHA-256 checksum column. It is hidden by default.",
        )

        self.settings_show_popup_chk = ttk.Checkbutton(
            appearance,
            text="Show completion pop-up after a job",
            variable=self.show_completion_popup_var,
            command=self._persist_settings,
        )
        self.settings_show_popup_chk.grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        self.settings_advanced_chk = ttk.Checkbutton(
            appearance,
            text="Open with Advanced settings expanded",
            variable=self.advanced_mode_var,
            command=self._on_toggle_advanced_mode,
        )
        self.settings_advanced_chk.grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        safety = ttk.LabelFrame(parent, text="Safety", padding=12)
        safety.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        safety.columnconfigure(0, weight=1)

        self.confirm_delete_chk = ttk.Checkbutton(
            safety,
            text="Ask before deleting original WAV files",
            variable=self.confirm_delete_var,
            command=self._persist_settings,
        )
        self.confirm_delete_chk.grid(row=0, column=0, sticky="w")
        add_tooltip(
            self.confirm_delete_chk,
            "Show a confirmation with a file-count summary before a deletion run.",
        )

        self.show_preflight_chk = ttk.Checkbutton(
            safety,
            text="Show the pre-flight summary before starting",
            variable=self.show_preflight_var,
            command=self._persist_settings,
        )
        self.show_preflight_chk.grid(row=1, column=0, sticky="w", pady=(4, 0))
        add_tooltip(
            self.show_preflight_chk,
            "Show how many files will be converted and whether originals are kept.",
        )

        monitor = ttk.LabelFrame(parent, text="Background monitor", padding=12)
        monitor.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        monitor.columnconfigure(1, weight=1)

        self.settings_background_chk = ttk.Checkbutton(
            monitor,
            text="Monitor the source folder in the background",
            variable=self.background_index_var,
            command=self._on_background_index_toggle,
        )
        self.settings_background_chk.grid(
            row=0, column=0, columnspan=3, sticky="w"
        )

        ttk.Label(monitor, text="Check every (seconds):").grid(
            row=1, column=0, sticky="w", pady=(8, 0)
        )
        self.settings_background_spin = ttk.Spinbox(
            monitor,
            from_=5,
            to=3600,
            width=7,
            textvariable=self.background_index_interval_var,
            command=self._on_background_interval_change,
        )
        self.settings_background_spin.grid(
            row=1, column=1, sticky="w", padx=(8, 0), pady=(8, 0)
        )
        self.settings_background_spin.bind(
            "<KeyRelease>", lambda _e: self._on_background_interval_change()
        )
        self.settings_background_spin.bind(
            "<FocusOut>", lambda _e: self._on_background_interval_change()
        )

        tools = ttk.LabelFrame(parent, text="Tools", padding=12)
        tools.grid(row=3, column=0, sticky="ew")
        tools.columnconfigure(3, weight=1)

        ttk.Button(
            tools,
            text="Auto Namer Settings…",
            command=self._open_namer_settings,
        ).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 6))
        ttk.Button(
            tools,
            text="Audio Content Checker…",
            command=self._open_loudness_checker,
        ).grid(row=0, column=1, sticky="w", padx=(0, 8), pady=(0, 6))
        ttk.Button(
            tools,
            text="Open Logs Folder",
            command=self._open_logs_dir,
        ).grid(row=0, column=2, sticky="w", padx=(0, 8), pady=(0, 6))
        ttk.Button(
            tools,
            text="Open Source Folder",
            command=self._open_source_folder,
        ).grid(row=1, column=0, sticky="w", padx=(0, 8))
        ttk.Button(
            tools,
            text="User Manual",
            command=self._open_user_manual,
        ).grid(row=1, column=1, sticky="w", padx=(0, 8))

    def _apply_theme(self) -> None:
        active = apply_theme(self.root, self.theme_var.get())
        if active == "light" and self.theme_var.get() == "Dark":
            self.theme_var.set("Light")
        if hasattr(self, "_main_canvas"):
            with contextlib.suppress(tk.TclError):
                self._main_canvas.configure(
                    background=self.root.cget("background")
                )
        if hasattr(self, "tree"):
            self._configure_tree_tags()
        if hasattr(self, "log_text"):
            self._update_log_colors()

    def _on_theme_changed(self, _event: tk.Event | None = None) -> None:
        self._apply_theme()
        self._persist_settings()

    def _set_settings_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else "readonly"
        if hasattr(self, "theme_combo"):
            self.theme_combo.configure(state=state)
