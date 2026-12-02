"""Main Tkinter application window for ChapelSound LectureConverter."""

from __future__ import annotations

import contextlib
import os
import tkinter as tk
from tkinter import ttk

from chapelsound.gui.theme import palette


class LogTabMixin:
    def _build_log_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(2, weight=1)

        header = ttk.Frame(parent)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(header, text="Log", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Label(
            header,
            text=f"Newest messages appear at the bottom ({self.paths.log_file.name}).",
            style="Hint.TLabel",
        ).pack(side=tk.LEFT, padx=(12, 0))
        ttk.Button(
            header, text="Open logs folder", command=self._open_logs_dir
        ).pack(side=tk.RIGHT)

        toolbar = ttk.Frame(parent)
        toolbar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ttk.Button(
            toolbar, text="Copy log", command=self._copy_log_view
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            toolbar, text="Clear view", command=self._clear_log_view
        ).pack(side=tk.LEFT)
        ttk.Button(
            toolbar,
            text="Back to Convert",
            command=lambda: self._select_tab("convert"),
        ).pack(side=tk.RIGHT)

        container = ttk.Frame(parent)
        container.grid(row=2, column=0, sticky="nsew")
        container.columnconfigure(0, weight=1)
        container.rowconfigure(0, weight=1)

        log_font = ("Consolas", 10) if os.name == "nt" else ("TkFixedFont", 10)
        self.log_text = tk.Text(
            container,
            wrap=tk.NONE,
            state=tk.DISABLED,
            font=log_font,
            relief=tk.FLAT,
            borderwidth=0,
        )
        ysb = ttk.Scrollbar(
            container, orient=tk.VERTICAL, command=self.log_text.yview
        )
        xsb = ttk.Scrollbar(
            container, orient=tk.HORIZONTAL, command=self.log_text.xview
        )
        self.log_text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        self._update_log_colors()

    def _update_log_colors(self) -> None:
        colors = palette(self.theme_var.get())
        with contextlib.suppress(tk.TclError):
            self.log_text.configure(
                background=colors["text_bg"],
                foreground=colors["text_fg"],
                insertbackground=colors["text_fg"],
            )
            self.log_text.tag_configure("error", foreground=colors["failed"])
            self.log_text.tag_configure("warning", foreground=colors["altered"])
            self.log_text.tag_configure("hint", foreground=colors["hint"])

    def _open_logs_dir(self) -> None:
        log_dir = self.paths.log_file.parent
        log_dir.mkdir(parents=True, exist_ok=True)
        self._open_folder(log_dir)

    def _copy_log_view(self) -> None:
        content = self.log_text.get("1.0", tk.END).strip()
        self.root.clipboard_clear()
        self.root.clipboard_append(content)

    def _clear_log_view(self) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)
