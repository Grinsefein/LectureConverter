"""Compatibility re-export shim for Auto Namer GUI classes."""

from __future__ import annotations

from chapelsound.gui.namer_dialog import NamerInspectionDialog
from chapelsound.gui.namer_settings import NamerSettingsDialog, _SlotRowWidgets
from chapelsound.gui.namer_workspace import (
    NamerWorkspace,
    _InspectionRowWidgets,
    _archive_options_from_settings,
    _format_duration,
    _type_display_label,
)

__all__ = [
    "NamerInspectionDialog",
    "NamerSettingsDialog",
    "NamerWorkspace",
    "_InspectionRowWidgets",
    "_SlotRowWidgets",
    "_archive_options_from_settings",
    "_format_duration",
    "_type_display_label",
]
