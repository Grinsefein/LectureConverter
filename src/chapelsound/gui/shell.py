"""Stock-ttk application shell pieces.

Only standard Tkinter/ttk widgets are used here.  There are deliberately no
custom styles, colours or fonts: the platform's native ttk theme is the whole
look and feel.
"""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import ttk

SECTION_LABELS: tuple[tuple[str, str], ...] = (
    ("recordings", "Recordings"),
    ("convert", "Convert"),
    ("library", "Library"),
    ("tools", "Tools"),
    ("settings", "Settings"),
)


class SidebarNav(ttk.Frame):
    """Left-hand section selector built from plain ttk radio buttons."""

    def __init__(
        self,
        parent: tk.Misc,
        on_select: Callable[[str], None],
        initial: str = "recordings",
    ) -> None:
        super().__init__(parent, padding=(10, 12))
        self._on_select = on_select
        self.section_var = tk.StringVar(value=initial)

        ttk.Label(self, text="ChapelSound").pack(anchor=tk.W, pady=(0, 12))

        for name, label in SECTION_LABELS:
            ttk.Radiobutton(
                self,
                text=label,
                value=name,
                variable=self.section_var,
                command=lambda selected=name: self._on_select(selected),
            ).pack(fill=tk.X, anchor=tk.W, pady=1)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(12, 8))

        self.source_var = tk.StringVar(value="Source: not configured")
        ttk.Label(
            self,
            textvariable=self.source_var,
            wraplength=170,
            justify=tk.LEFT,
        ).pack(anchor=tk.W)

    def select(self, name: str) -> None:
        self.section_var.set(name)

    def set_source_status(self, text: str) -> None:
        self.source_var.set(text)


class StatusBar(ttk.Frame):
    """Bottom status bar with progress, cancel and log controls."""

    def __init__(
        self,
        parent: tk.Misc,
        on_cancel: Callable[[], None],
        on_toggle_log: Callable[[], None],
    ) -> None:
        super().__init__(parent, padding=(8, 4))
        self._on_toggle_log = on_toggle_log
        self._is_indeterminate = False

        self.status_var = tk.StringVar(value="Ready")
        self.percent_var = tk.StringVar(value="")
        self.source_var = tk.StringVar(value="Source: —")
        self.monitor_var = tk.StringVar(value="Monitor: off")
        self.log_alert_var = tk.StringVar(value="")

        self.columnconfigure(0, weight=1)

        row = ttk.Frame(self)
        row.grid(row=0, column=0, sticky="ew")
        row.columnconfigure(1, weight=1)

        ttk.Label(row, textvariable=self.status_var, anchor=tk.W).grid(
            row=0, column=0, sticky="w"
        )
        self.progress = ttk.Progressbar(
            row, mode="determinate", maximum=100, value=0
        )
        self.progress.grid(row=0, column=1, sticky="ew", padx=(8, 8))
        ttk.Label(row, textvariable=self.percent_var, width=6, anchor=tk.E).grid(
            row=0, column=2, sticky="e"
        )
        self.cancel_button = ttk.Button(
            row, text="Cancel", command=on_cancel, state=tk.DISABLED
        )
        self.cancel_button.grid(row=0, column=3, padx=(8, 0))
        self.log_button = ttk.Button(
            row, text="Log", command=self._on_toggle_log
        )
        self.log_button.grid(row=0, column=4, padx=(8, 0))

        meta_row = ttk.Frame(self)
        meta_row.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        meta_row.columnconfigure(0, weight=1)
        ttk.Label(meta_row, textvariable=self.source_var, anchor=tk.W).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(meta_row, textvariable=self.monitor_var, anchor=tk.E).grid(
            row=0, column=1, sticky="e", padx=(12, 0)
        )
        ttk.Label(meta_row, textvariable=self.log_alert_var, anchor=tk.E).grid(
            row=0, column=2, sticky="e", padx=(12, 0)
        )

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def set_progress(self, fraction: float | None, *, busy: bool = False) -> None:
        if fraction is None:
            if busy:
                if not self._is_indeterminate:
                    self._is_indeterminate = True
                    self.progress.configure(mode="indeterminate")
                    self.progress.start(12)
                self.percent_var.set("…")
            else:
                if self._is_indeterminate:
                    self.progress.stop()
                    self._is_indeterminate = False
                    self.progress.configure(mode="determinate")
                self.progress.configure(value=0)
                self.percent_var.set("")
            return
        if self._is_indeterminate:
            self.progress.stop()
            self._is_indeterminate = False
            self.progress.configure(mode="determinate")
        fraction = max(0.0, min(1.0, fraction))
        self.progress.configure(value=fraction * 100)
        self.percent_var.set(f"{round(fraction * 100)}%")

    def set_cancel_enabled(self, enabled: bool) -> None:
        self.cancel_button.configure(state=tk.NORMAL if enabled else tk.DISABLED)

    def set_source_status(self, text: str) -> None:
        self.source_var.set(text)

    def set_monitor_status(self, text: str) -> None:
        self.monitor_var.set(text)

    def set_log_visible(self, visible: bool) -> None:
        self.log_button.configure(text="Hide log" if visible else "Log")
        if visible:
            self.log_alert_var.set("")

    def set_log_alerts(self, warnings: int, errors: int) -> None:
        parts: list[str] = []
        if errors:
            parts.append(f"{errors} error(s)")
        if warnings:
            parts.append(f"{warnings} warning(s)")
        self.log_alert_var.set(" · ".join(parts))


class LogDock(ttk.Frame):
    """Collapsible persistent log at the bottom of the window."""

    def __init__(
        self,
        parent: tk.Misc,
        log_file_name: str,
        on_open_logs: Callable[[], None],
        on_hide: Callable[[], None],
        height_lines: int = 8,
    ) -> None:
        super().__init__(parent, padding=(8, 6))
        self._on_hide = on_hide

        header = ttk.Frame(self)
        header.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(header, text="Log").pack(side=tk.LEFT)
        ttk.Label(
            header,
            text=f"Newest messages appear at the bottom ({log_file_name}).",
        ).pack(side=tk.LEFT, padx=(12, 0))
        ttk.Button(header, text="Hide", command=self._on_hide).pack(
            side=tk.RIGHT
        )
        ttk.Button(
            header, text="Open logs folder", command=on_open_logs
        ).pack(side=tk.RIGHT, padx=(0, 6))
        ttk.Button(header, text="Clear view", command=self.clear).pack(
            side=tk.RIGHT, padx=(0, 6)
        )
        ttk.Button(header, text="Copy log", command=self.copy).pack(
            side=tk.RIGHT, padx=(0, 6)
        )

        container = ttk.Frame(self)
        container.pack(fill=tk.BOTH, expand=True)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(0, weight=1)

        self.text = tk.Text(
            container,
            wrap=tk.NONE,
            state=tk.DISABLED,
            height=max(4, min(24, height_lines)),
            font="TkFixedFont",
            relief=tk.FLAT,
            borderwidth=0,
        )
        ysb = ttk.Scrollbar(
            container, orient=tk.VERTICAL, command=self.text.yview
        )
        xsb = ttk.Scrollbar(
            container, orient=tk.HORIZONTAL, command=self.text.xview
        )
        self.text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")

    def copy(self) -> None:
        content = self.text.get("1.0", tk.END).strip()
        self.clipboard_clear()
        self.clipboard_append(content)

    def clear(self) -> None:
        self.text.configure(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        self.text.configure(state=tk.DISABLED)
