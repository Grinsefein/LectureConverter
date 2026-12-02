"""Compatibility Toplevel wrapper around :class:`NamerWorkspace`."""

from __future__ import annotations

from collections.abc import Callable
import logging
import tkinter as tk

from chapelsound.db import LectureIndexDB
from chapelsound.gui.namer_workspace import NamerWorkspace


class NamerInspectionDialog(tk.Toplevel):
    """Compatibility window wrapper around :class:`NamerWorkspace`.

    The normal application embeds ``NamerWorkspace`` directly in the
    Recordings screen.  This wrapper is kept for callers that still want the
    old standalone inspection window.
    """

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
        self.workspace = NamerWorkspace(
            self,
            get_settings=get_settings,
            on_save_settings=on_save_settings,
            db=db,
            logger=logger,
            on_close=on_close or (lambda: None),
        )
        self.workspace.pack(fill=tk.BOTH, expand=True)
        self.protocol("WM_DELETE_WINDOW", self._handle_close)

    def rescan(self) -> None:
        self.workspace.rescan()

    def is_busy(self) -> bool:
        return self.workspace.is_busy()

    def _handle_close(self) -> None:
        self.workspace._handle_close()
        if self.winfo_exists():
            self.destroy()
