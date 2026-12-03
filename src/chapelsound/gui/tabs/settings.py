"""Settings tab for the ChapelSound main window."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from chapelsound.gui.tooltip import add_tooltip


class SettingsTabMixin:
    def _build_settings_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        # Settings must remain reachable on small screens, so the whole tab
        # scrolls instead of clipping the lower sections.
        canvas = tk.Canvas(parent, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(
            parent, orient=tk.VERTICAL, command=canvas.yview
        )
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        parent = ttk.Frame(canvas, padding=4)
        parent.columnconfigure(0, weight=1)
        window_id = canvas.create_window((0, 0), window=parent, anchor="nw")
        parent.bind(
            "<Configure>",
            lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(window_id, width=event.width),
        )

        def _on_mousewheel(event: tk.Event) -> None:
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(1, "units")
            elif getattr(event, "delta", 0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        def _bind_wheel(_event: tk.Event) -> None:
            canvas.bind_all("<MouseWheel>", _on_mousewheel)
            canvas.bind_all("<Button-4>", _on_mousewheel)
            canvas.bind_all("<Button-5>", _on_mousewheel)

        def _unbind_wheel(_event: tk.Event) -> None:
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")

        canvas.bind("<Enter>", _bind_wheel)
        canvas.bind("<Leave>", _unbind_wheel)

        appearance = ttk.LabelFrame(parent, text="Appearance", padding=12)
        appearance.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        appearance.columnconfigure(1, weight=1)

        self.show_sha_chk = ttk.Checkbutton(
            appearance,
            text="Show SHA-256 column in the Library",
            variable=self.show_sha_var,
            command=self._on_show_sha_changed,
        )
        self.show_sha_chk.grid(row=0, column=0, columnspan=2, sticky="w")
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
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        self.settings_advanced_chk = ttk.Checkbutton(
            appearance,
            text="Open with Advanced settings expanded",
            variable=self.advanced_mode_var,
            command=self._on_toggle_advanced_mode,
        )
        self.settings_advanced_chk.grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(4, 0)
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

        recordings = ttk.LabelFrame(
            parent, text="Recording workflow", padding=12
        )
        recordings.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        recordings.columnconfigure(0, weight=1)

        summary = (
            f"Source: {self.settings.get('namer_source_dir') or 'not configured'}\n"
            f"Recordings: {self.settings.get('namer_recordings_dir') or 'not configured'}"
        )
        ttk.Label(recordings, text=summary, justify=tk.LEFT).grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )
        ttk.Button(
            recordings,
            text="Open recording settings…",
            command=self._open_namer_settings,
        ).grid(row=1, column=0, sticky="w", pady=(0, 8))

        self.auto_scan_chk = ttk.Checkbutton(
            recordings,
            text="Scan the source automatically when it appears or the app starts",
            variable=self.recordings_auto_scan_var,
            command=self._persist_settings,
        )
        self.auto_scan_chk.grid(row=2, column=0, sticky="w")

        self.auto_refresh_chk = ttk.Checkbutton(
            recordings,
            text="Refresh the plan when new files appear",
            variable=self.recordings_auto_refresh_var,
            command=self._persist_settings,
        )
        self.auto_refresh_chk.grid(row=3, column=0, sticky="w", pady=(4, 0))

        self.auto_run_chk = ttk.Checkbutton(
            recordings,
            text="Run the pipeline automatically when the plan is clean (opt-in)",
            variable=self.recordings_auto_run_var,
            command=self._persist_settings,
        )
        self.auto_run_chk.grid(row=4, column=0, sticky="w", pady=(4, 0))
        add_tooltip(
            self.auto_run_chk,
            "When enabled, a clean plan is copied and converted without another "
            "click. Review the plan first; duplicates and blocked rows stop auto-run.",
        )

        logs = ttk.LabelFrame(parent, text="Logs and help", padding=12)
        logs.grid(row=4, column=0, sticky="ew")
        logs.columnconfigure(2, weight=1)
        ttk.Button(
            logs, text="Open logs folder", command=self._open_logs_dir
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Button(
            logs, text="User manual", command=self._open_user_manual
        ).grid(row=0, column=1, sticky="w", padx=(0, 8))
        ttk.Button(
            logs, text="Keyboard shortcuts", command=self._show_shortcuts
        ).grid(row=0, column=2, sticky="w")

    def _set_settings_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else "readonly"
