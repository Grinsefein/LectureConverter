"""Lightweight tooltip helpers for Tkinter widgets."""

from __future__ import annotations

import tkinter as tk


class ToolTip:
    """Show a short help text after the pointer rests on a widget."""

    def __init__(
        self,
        widget: tk.Widget,
        text: str,
        *,
        delay_ms: int = 450,
        wraplength: int = 360,
    ) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self.wraplength = wraplength
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None

        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if self._tip is not None or not self.text:
            return
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + 14
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
        except tk.TclError:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            tip,
            text=self.text,
            justify=tk.LEFT,
            background="#ffffe1",
            relief=tk.SOLID,
            borderwidth=1,
            padx=6,
            pady=4,
            wraplength=self.wraplength,
        )
        label.pack()
        self._tip = tip

    def _hide(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


def add_tooltip(widget: tk.Widget | str, text: str) -> ToolTip:
    """Convenience wrapper used by the GUI builders."""
    return ToolTip(widget, text)


class TreeHeadingToolTip:
    """Show help for the table column under the pointer."""

    def __init__(
        self,
        tree: tk.Widget,
        descriptions: dict[str, str],
        *,
        delay_ms: int = 450,
        wraplength: int = 380,
    ) -> None:
        self.tree = tree
        self.descriptions = descriptions
        self.delay_ms = delay_ms
        self.wraplength = wraplength
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None
        self._column: str | None = None
        self._x = 0
        self._y = 0

        tree.bind("<Motion>", self._motion, add="+")
        tree.bind("<Leave>", self._hide, add="+")

    def _column_at(self, event: tk.Event) -> str | None:
        try:
            if self.tree.identify_region(event.x, event.y) != "heading":
                return None
            ident = self.tree.identify_column(event.x)
            index = int(ident.lstrip("#")) - 1
            columns = tuple(str(c) for c in self.tree["columns"])
        except (tk.TclError, ValueError, IndexError):
            return None
        if 0 <= index < len(columns):
            return columns[index]
        return None

    def _motion(self, event: tk.Event) -> None:
        column = self._column_at(event)
        if column != self._column:
            self._hide()
            self._column = column
            self._x = event.x_root
            self._y = event.y_root
            if column is not None:
                self._after_id = self.tree.after(self.delay_ms, self._show)
        elif column is not None:
            self._x = event.x_root
            self._y = event.y_root

    def _show(self) -> None:
        self._after_id = None
        if self._tip is not None or self._column is None:
            return
        text = self.descriptions.get(self._column, "")
        if not text:
            return
        tip = tk.Toplevel(self.tree)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{self._x + 12}+{self._y + 18}")
        tk.Label(
            tip,
            text=text,
            justify=tk.LEFT,
            background="#ffffe1",
            relief=tk.SOLID,
            borderwidth=1,
            padx=6,
            pady=4,
            wraplength=self.wraplength,
        ).pack()
        self._tip = tip

    def _hide(self, _event: tk.Event | None = None) -> None:
        if self._after_id is not None:
            try:
                self.tree.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


def add_tree_heading_tooltips(
    tree: tk.Widget, descriptions: dict[str, str]
) -> TreeHeadingToolTip:
    """Attach column descriptions to a ``ttk.Treeview`` header row."""
    return TreeHeadingToolTip(tree, descriptions)


class TreeCellToolTip:
    """Show the full value of a truncated Treeview cell on hover."""

    def __init__(
        self,
        tree: tk.Widget,
        column: str,
        *,
        delay_ms: int = 500,
        wraplength: int = 520,
    ) -> None:
        self.tree = tree
        self.column = column
        self.delay_ms = delay_ms
        self.wraplength = wraplength
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None
        self._text = ""
        self._x = 0
        self._y = 0

        tree.bind("<Motion>", self._motion, add="+")
        tree.bind("<Leave>", self._hide, add="+")

    def _cell_text(self, event: tk.Event) -> str:
        try:
            row = self.tree.identify_row(event.y)
            if not row:
                return ""
            columns = tuple(str(c) for c in self.tree["columns"])
            if self.column not in columns:
                return ""
            values = self.tree.item(row, "values")
            index = columns.index(self.column)
            return str(values[index]) if index < len(values) else ""
        except (tk.TclError, IndexError, ValueError):
            return ""

    def _motion(self, event: tk.Event) -> None:
        text = self._cell_text(event)
        if text != self._text:
            self._hide()
            self._text = text
            self._x = event.x_root
            self._y = event.y_root
            if text:
                self._after_id = self.tree.after(self.delay_ms, self._show)
        elif text:
            self._x = event.x_root
            self._y = event.y_root

    def _show(self) -> None:
        self._after_id = None
        if self._tip is not None or not self._text:
            return
        tip = tk.Toplevel(self.tree)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{self._x + 12}+{self._y + 18}")
        tk.Label(
            tip,
            text=self._text,
            justify=tk.LEFT,
            background="#ffffe1",
            relief=tk.SOLID,
            borderwidth=1,
            padx=6,
            pady=4,
            wraplength=self.wraplength,
        ).pack()
        self._tip = tip

    def _hide(self, _event: tk.Event | None = None) -> None:
        if self._after_id is not None:
            try:
                self.tree.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


def add_tree_cell_tooltip(tree: tk.Widget, column: str) -> TreeCellToolTip:
    return TreeCellToolTip(tree, column)
