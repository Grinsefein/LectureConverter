"""Theme handling for the ChapelSound GUI.

``sv-ttk`` is an optional dependency (``pip install chapelsound[theme]``).
Without it the application keeps a clean native ttk look and only Light mode
is offered.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

try:  # pragma: no cover - exercised only when the optional extra is installed
    import sv_ttk
except Exception:  # noqa: BLE001
    sv_ttk = None


THEME_NAMES: tuple[str, ...] = ("Light", "Dark")

_PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#f5f6f8",
        "fg": "#1f2328",
        "accent": "#2563eb",
        "accent_fg": "#ffffff",
        "danger": "#b00020",
        "hint": "#5c636a",
        "text_bg": "#ffffff",
        "text_fg": "#1f2328",
        "select_bg": "#dbeafe",
        "converted": "#1b6e1b",
        "failed": "#b00020",
        "skipped": "#5c636a",
        "pending": "#9a6700",
        "cloud_only": "#0550ae",
        "altered": "#bc4c00",
        "renamed": "#6f42c1",
        "missing": "#b00020",
        "moved": "#6e7781",
    },
    "dark": {
        "bg": "#161b22",
        "fg": "#e6edf3",
        "accent": "#3b82f6",
        "accent_fg": "#ffffff",
        "danger": "#ff7b72",
        "hint": "#8b949e",
        "text_bg": "#0d1117",
        "text_fg": "#e6edf3",
        "select_bg": "#1f6feb",
        "converted": "#7ee787",
        "failed": "#ff7b72",
        "skipped": "#8b949e",
        "pending": "#d29922",
        "cloud_only": "#79c0ff",
        "altered": "#ffa657",
        "renamed": "#d2a8ff",
        "missing": "#ff7b72",
        "moved": "#8b949e",
    },
}


def sv_ttk_available() -> bool:
    return sv_ttk is not None


def available_theme_names() -> tuple[str, ...]:
    return THEME_NAMES if sv_ttk_available() else ("Light",)


def palette(theme: str) -> dict[str, str]:
    return _PALETTES["dark" if theme.lower() == "dark" else "light"]


def _configure_fonts(root: tk.Misc) -> None:
    try:
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            base = tkfont.nametofont(name)
            if base.cget("size") < 11:
                base.configure(size=11)
    except tk.TclError:
        pass


def apply_theme(root: tk.Misc, theme: str) -> str:
    """Apply *theme* and return the theme that was actually activated."""
    requested = "dark" if str(theme).lower() == "dark" else "light"
    active = requested if sv_ttk_available() and requested == "dark" else "light"
    colors = palette(active)
    style = ttk.Style(root)

    if sv_ttk_available():
        try:
            sv_ttk.set_theme(active)
        except tk.TclError:
            active = "light"
            colors = palette(active)
    else:
        try:
            if "clam" in style.theme_names():
                style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=colors["bg"], foreground=colors["fg"])
        style.configure("TFrame", background=colors["bg"])
        style.configure("TLabelframe", background=colors["bg"])
        style.configure("TLabelframe.Label", background=colors["bg"])
        style.configure("TLabel", background=colors["bg"], foreground=colors["fg"])
        style.configure("TCheckbutton", background=colors["bg"], foreground=colors["fg"])
        style.configure("TRadiobutton", background=colors["bg"], foreground=colors["fg"])

    _configure_fonts(root)
    defaults = {
        "TLabel": 11,
        "TButton": 11,
        "TCheckbutton": 11,
        "TRadiobutton": 11,
        "TEntry": 11,
        "TCombobox": 11,
        "TSpinbox": 11,
        "TMenubutton": 11,
    }
    for name, size in defaults.items():
        style.configure(name, font=("TkDefaultFont", size))
    style.configure("TLabelframe.Label", font=("TkDefaultFont", 11, "bold"))
    style.configure("TNotebook.Tab", padding=(18, 8), font=("TkDefaultFont", 11))
    style.configure("Treeview", rowheight=26, font=("TkDefaultFont", 11))
    style.configure("Treeview.Heading", font=("TkDefaultFont", 11, "bold"))
    style.configure(
        "Accent.TButton",
        font=("TkDefaultFont", 12, "bold"),
        padding=(22, 11),
        foreground=colors["accent_fg"],
        background=colors["accent"],
    )
    style.map(
        "Accent.TButton",
        background=[("active", colors["accent"]), ("disabled", colors["hint"])],
        foreground=[("disabled", colors["bg"])],
    )
    style.configure("Danger.TCheckbutton", foreground=colors["danger"])
    style.configure("Danger.TLabel", foreground=colors["danger"])
    style.configure("Hint.TLabel", foreground=colors["hint"])
    style.configure("Progress.TLabel", font=("TkDefaultFont", 12, "bold"))
    style.configure("Title.TLabel", font=("TkDefaultFont", 13, "bold"))

    try:
        root.configure(background=colors["bg"])
    except tk.TclError:
        pass
    return active
