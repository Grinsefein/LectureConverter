"""In-app help viewer and Markdown/HTML manual output."""

from __future__ import annotations

import html
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
import webbrowser

from chapelsound.help_content import USER_MANUAL_MARKDOWN


def _inline(text: str) -> str:
    escaped = html.escape(text)
    # Code spans first, then bold, then emphasis.
    escaped = escaped.replace("`", "\x00")
    parts = escaped.split("\x00")
    for idx in range(1, len(parts), 2):
        parts[idx] = f"<code>{parts[idx]}</code>"
    escaped = "\x00".join(parts)
    escaped = _replace_pairs(escaped, "**", "strong")
    escaped = _replace_pairs(escaped, "__", "strong")
    escaped = _replace_pairs(escaped, "*", "em")
    return escaped


def _replace_pairs(text: str, marker: str, tag: str) -> str:
    pieces = text.split(marker)
    if len(pieces) < 3:
        return text
    out: list[str] = []
    for idx, piece in enumerate(pieces):
        out.append(piece)
        if idx < len(pieces) - 1:
            out.append(f"<{tag}>" if idx % 2 == 0 else f"</{tag}>")
    return "".join(out)


def markdown_to_html(markdown_text: str, *, title: str = "User Manual") -> str:
    """Convert the small Markdown subset used by the manual to HTML."""
    lines = markdown_text.splitlines()
    out: list[str] = []
    in_code = False
    in_list = False
    in_table = False
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            out.append(f"<p>{_inline(' '.join(paragraph))}</p>")
            paragraph = []

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    def close_table() -> None:
        nonlocal in_table
        if in_table:
            out.append("</tbody></table>")
            in_table = False

    for raw in lines:
        line = raw.rstrip()
        if line.startswith("```"):
            flush_paragraph()
            close_list()
            close_table()
            if in_code:
                out.append("</code></pre>")
            else:
                out.append("<pre><code>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line))
            continue
        if not line.strip():
            flush_paragraph()
            close_list()
            close_table()
            continue
        if line.startswith("#"):
            flush_paragraph()
            close_list()
            close_table()
            level = len(line) - len(line.lstrip("#"))
            level = max(1, min(level, 4))
            out.append(f"<h{level}>{_inline(line[level:].strip())}</h{level}>")
            continue
        if line.startswith("|"):
            flush_paragraph()
            close_list()
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(set(c) <= {"-", ":", " "} and c for c in cells):
                continue
            if not in_table:
                out.append("<table><tbody>")
                in_table = True
                out.append(
                    "<tr>"
                    + "".join(f"<th>{_inline(c)}</th>" for c in cells)
                    + "</tr>"
                )
            else:
                out.append(
                    "<tr>"
                    + "".join(f"<td>{_inline(c)}</td>" for c in cells)
                    + "</tr>"
                )
            continue
        if line.startswith(("- ", "* ")):
            flush_paragraph()
            close_table()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(line[2:].strip())}</li>")
            continue
        paragraph.append(line.strip())
        close_table()

    flush_paragraph()
    close_list()
    close_table()
    if in_code:
        out.append("</code></pre>")
    body = "\n".join(out)
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{html.escape(title)}</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;"
        "max-width:900px;margin:2rem auto;padding:0 1rem;line-height:1.55;color:#222}"
        "h1,h2,h3{line-height:1.2}h2{border-bottom:1px solid #ddd;padding-bottom:.25rem}"
        "code{background:#f3f3f3;padding:.1rem .25rem;border-radius:3px}"
        "pre{background:#f6f8fa;padding:1rem;overflow:auto;border-radius:6px}"
        "table{border-collapse:collapse;margin:1rem 0}th,td{border:1px solid #ccc;"
        "padding:.4rem .6rem;text-align:left}th{background:#f3f3f3}"
        "blockquote{border-left:4px solid #ddd;margin-left:0;padding-left:1rem;color:#555}"
        "</style></head><body>"
        f"{body}</body></html>"
    )


def write_manual_markdown(path: Path) -> Path:
    path.write_text(USER_MANUAL_MARKDOWN, encoding="utf-8")
    return path


def write_manual_html(path: Path) -> Path:
    path.write_text(markdown_to_html(USER_MANUAL_MARKDOWN), encoding="utf-8")
    return path


def open_manual_in_browser() -> None:
    target = Path(tempfile.gettempdir()) / "chapelsound_user_manual.html"
    try:
        write_manual_html(target)
    except OSError:
        return
    webbrowser.open(target.as_uri())


def manual_headings(markdown_text: str) -> list[tuple[int, str, str]]:
    """Return ``(level, title, source_line)`` for every heading in the manual."""
    headings: list[tuple[int, str, str]] = []
    for raw in markdown_text.splitlines():
        line = raw.rstrip()
        if not line.startswith("#"):
            continue
        level = len(line) - len(line.lstrip("#"))
        title = line[level:].strip()
        if title:
            headings.append((level, title, line))
    return headings


class ManualDialog(tk.Toplevel):
    """Navigable in-app viewer for the user manual."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.title("ChapelSound User Manual")
        self.geometry("980x720")
        self.minsize(620, 420)

        self._heading_by_iid: dict[str, tuple[str, str]] = {}
        self._search_status_var = tk.StringVar(value="")

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill=tk.BOTH, expand=True)

        toolbar = ttk.Frame(frame)
        toolbar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(toolbar, text="Search:").pack(side=tk.LEFT)
        self._search_var = tk.StringVar(value="")
        search_entry = ttk.Entry(
            toolbar, textvariable=self._search_var, width=24
        )
        search_entry.pack(side=tk.LEFT, padx=(4, 4))
        search_entry.bind("<Return>", lambda _e: self._find_next())
        ttk.Button(toolbar, text="Find next", command=self._find_next).pack(
            side=tk.LEFT
        )
        ttk.Label(toolbar, textvariable=self._search_status_var).pack(
            side=tk.LEFT, padx=(10, 0)
        )
        ttk.Button(
            toolbar, text="Open in Browser", command=open_manual_in_browser
        ).pack(side=tk.RIGHT)
        self._search_entry = search_entry

        paned = ttk.PanedWindow(frame, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        nav_frame = ttk.Frame(paned, padding=(0, 0, 8, 0))
        nav_frame.columnconfigure(0, weight=1)
        nav_frame.rowconfigure(1, weight=1)
        ttk.Label(nav_frame, text="Contents").grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        self._toc = ttk.Treeview(
            nav_frame, show="tree", selectmode="browse", height=20
        )
        toc_scroll = ttk.Scrollbar(
            nav_frame, orient=tk.VERTICAL, command=self._toc.yview
        )
        self._toc.configure(yscrollcommand=toc_scroll.set)
        self._toc.grid(row=1, column=0, sticky="nsew")
        toc_scroll.grid(row=1, column=1, sticky="ns")
        self._toc.bind("<<TreeviewSelect>>", self._on_toc_select)
        paned.add(nav_frame)

        text_frame = ttk.Frame(paned)
        scrollbar = ttk.Scrollbar(text_frame, orient=tk.VERTICAL)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        viewer = tk.Text(
            text_frame,
            wrap=tk.WORD,
            yscrollcommand=scrollbar.set,
            padx=12,
            pady=10,
            relief=tk.FLAT,
        )
        viewer.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.configure(command=viewer.yview)
        viewer.insert("1.0", USER_MANUAL_MARKDOWN)
        viewer.configure(state=tk.DISABLED)
        self.viewer = viewer
        paned.add(text_frame)

        self._populate_toc()
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Control-f>", lambda _event: self._focus_search())
        self.bind("<Control-F>", lambda _event: self._focus_search())
        self.transient(parent)
        self.lift()
        self.focus_set()

    def _populate_toc(self) -> None:
        stack: list[tuple[int, str]] = []
        for idx, (level, title, line) in enumerate(
            manual_headings(USER_MANUAL_MARKDOWN)
        ):
            while stack and stack[-1][0] >= level:
                stack.pop()
            parent = stack[-1][1] if stack else ""
            iid = f"heading-{idx}"
            self._toc.insert(
                parent,
                "end",
                iid=iid,
                text=title,
                open=level <= 2,
            )
            stack.append((level, iid))
            self._heading_by_iid[iid] = (title, line)
        roots = self._toc.get_children("")
        if roots:
            self._toc.selection_set(roots[0])
            self._toc.focus(roots[0])

    def _focus_search(self) -> str:
        self._search_entry.focus_set()
        self._search_entry.select_range(0, tk.END)
        return "break"

    def _on_toc_select(self, _event: tk.Event | None = None) -> None:
        selection = self._toc.selection()
        if not selection:
            return
        title, line = self._heading_by_iid.get(selection[0], ("", ""))
        if not line:
            return
        index = self.viewer.search(line, "1.0", tk.END)
        if not index and title:
            index = self.viewer.search(title, "1.0", tk.END)
        if index:
            self.viewer.see(index)
            self.viewer.mark_set(tk.INSERT, index)

    def _find_next(self) -> None:
        needle = self._search_var.get().strip()
        if not needle:
            self._search_status_var.set("Type something to find.")
            return
        start = self.viewer.index(tk.INSERT)
        index = self.viewer.search(
            needle, f"{start}+1c", tk.END, nocase=True
        )
        wrapped = False
        if not index:
            index = self.viewer.search(needle, "1.0", tk.END, nocase=True)
            wrapped = True
        if not index:
            self._search_status_var.set(f"No match for {needle!r}.")
            return
        end = f"{index}+{len(needle)}c"
        self.viewer.tag_remove(tk.SEL, "1.0", tk.END)
        self.viewer.tag_add(tk.SEL, index, end)
        self.viewer.mark_set(tk.INSERT, end)
        self.viewer.see(index)
        self._search_status_var.set(
            "Wrapped to the top." if wrapped else "Match found."
        )
