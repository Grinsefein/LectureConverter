"""Manual conversion dialog.

The dialog hosts the existing converter UI.  It stays a singleton: opening it
again raises the current window instead of creating a second converter.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk


class ManualConversionDialog(tk.Toplevel):
    def __init__(self, app: object) -> None:
        super().__init__(app.root)  # type: ignore[attr-defined]
        self.app = app
        self.title("Manual conversion")
        geometry = str(
            app.settings.get("manual_conversion_geometry", "")  # type: ignore[attr-defined]
            or "1040x760"
        )
        self.geometry(geometry)
        self.minsize(820, 560)
        self.transient(app.root)  # type: ignore[attr-defined]

        outer = ttk.Frame(self, padding=8)
        outer.pack(fill=tk.BOTH, expand=True)

        self.content = ttk.Frame(outer)
        self.content.pack(fill=tk.BOTH, expand=True)
        app._build_convert_tab(self.content)  # type: ignore[attr-defined]

        self.protocol("WM_DELETE_WINDOW", self._on_close)

        try:
            app._initialise_convert_controls()  # type: ignore[attr-defined]
        except Exception:
            pass
        if getattr(app, "is_busy", False):
            try:
                app._set_convert_busy(True)  # type: ignore[attr-defined]
                app._set_cancel_enabled(True)  # type: ignore[attr-defined]
                app._update_start_button_state()  # type: ignore[attr-defined]
            except Exception:
                pass

    def _on_close(self) -> None:
        worker = getattr(self.app, "worker_thread", None)
        if worker is not None and worker.is_alive():
            choice = messagebox.askyesnocancel(
                "Conversion Running",
                "A conversion is still running.\n\n"
                "Yes: Keep running and track progress in the status bar\n"
                "No: Cancel conversion and close\n"
                "Cancel: Keep this window open",
                parent=self,
            )
            if choice is None:
                return
            if choice is False:
                self.app.cancel_job()  # type: ignore[attr-defined]
                worker.join(timeout=3.0)

        try:
            self.app.settings["manual_conversion_geometry"] = self.geometry()  # type: ignore[attr-defined]
            self.app._persist_settings()  # type: ignore[attr-defined]
        except Exception:
            pass

        if getattr(self.app, "_manual_dialog", None) is self:
            self.app._manual_dialog = None  # type: ignore[attr-defined]
        self.destroy()

    def preload(
        self, paths: list[Path], force: bool = False, folder: Path | None = None
    ) -> None:
        if folder is not None:
            self.app.target_mode_var.set("folder")  # type: ignore[attr-defined]
            self.app.source_path_var.set(str(folder))  # type: ignore[attr-defined]
        else:
            self.app.selected_wav_files = list(paths)  # type: ignore[attr-defined]
            self.app.target_mode_var.set("files")  # type: ignore[attr-defined]
            self.app.source_path_var.set(  # type: ignore[attr-defined]
                self.app._selected_files_summary()  # type: ignore[attr-defined]
            )
        self.app.force_reconvert_var.set(force)  # type: ignore[attr-defined]
        try:
            self.app._on_target_mode_changed()  # type: ignore[attr-defined]
        except Exception:
            pass
        self.deiconify()
        self.lift()
        self.focus_set()
