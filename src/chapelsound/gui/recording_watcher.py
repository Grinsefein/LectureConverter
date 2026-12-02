"""Small source-folder watcher for the Recordings screen.

The watcher does not touch files.  It only reports availability changes and
directory modification stamps so the application can rescan when a recorder
drive appears or new recordings are written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable


class RecordingSourceWatcher:
    def __init__(
        self,
        get_source_dir: Callable[[], Path | None],
        on_appeared: Callable[[Path], None],
        on_changed: Callable[[Path], None],
        on_disappeared: Callable[[Path | None], None],
    ) -> None:
        self._get_source_dir = get_source_dir
        self._on_appeared = on_appeared
        self._on_changed = on_changed
        self._on_disappeared = on_disappeared
        self._was_available = False
        self._last_stamp: float | None = None

    def poll(self) -> None:
        source = self._get_source_dir()
        available = source is not None and source.is_dir()

        if available and not self._was_available:
            self._on_appeared(source)
        elif not available and self._was_available:
            self._on_disappeared(source)

        if available:
            try:
                stamp = source.stat().st_mtime
            except OSError:
                stamp = None
            if (
                self._last_stamp is not None
                and stamp is not None
                and stamp != self._last_stamp
            ):
                self._on_changed(source)
            self._last_stamp = stamp
        else:
            self._last_stamp = None

        self._was_available = available
