"""Headless smoke tests for the GUI package.

These catch syntax/import breakage (the kind a ``compileall`` run finds) without
requiring a display, which is what CI and the plain unittest runs use.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from chapelsound.gui.app import LectureConverterApp
from chapelsound.gui.manual import manual_headings, markdown_to_html
from chapelsound.help_content import USER_MANUAL_MARKDOWN

PACKAGE_ROOT = Path(__file__).resolve().parent.parent / "src" / "chapelsound"


class TestGuiSmoke(unittest.TestCase):
    def test_every_module_parses(self) -> None:
        failures: list[str] = []
        for path in sorted(PACKAGE_ROOT.rglob("*.py")):
            try:
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except SyntaxError as exc:  # pragma: no cover - failure path
                failures.append(f"{path}: {exc}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_main_gui_module_imports(self) -> None:
        # Importing tkinter and building classes is safe without a display;
        # only instantiating Tk() needs one.
        import chapelsound.gui.app  # noqa: F401
        import chapelsound.gui.jobs  # noqa: F401
        import chapelsound.gui.loudness_dialog  # noqa: F401
        import chapelsound.gui.manual_conversion  # noqa: F401
        import chapelsound.gui.namer_dialog  # noqa: F401
        import chapelsound.gui.namer_inspection  # noqa: F401
        import chapelsound.gui.namer_settings  # noqa: F401
        import chapelsound.gui.namer_workspace  # noqa: F401
        import chapelsound.gui.recording_watcher  # noqa: F401
        import chapelsound.gui.screens.recordings  # noqa: F401
        import chapelsound.gui.screens.tools  # noqa: F401
        import chapelsound.gui.series_manager  # noqa: F401
        import chapelsound.gui.shell  # noqa: F401
        import chapelsound.namer.series  # noqa: F401

    def test_manual_markdown_is_complete(self) -> None:
        for heading in (
            "## Quick start (Recordings)",
            "## Manual conversion",
            "## Navigation and log dock",
            "## MP3 + FLAC dual output",
            "### Auto-scan vs auto-run",
            "### Testimony retention",
            "### Multiple series in one week",
            "## Audio Content Checker",
            "## Keyboard shortcuts",
        ):
            self.assertIn(heading, USER_MANUAL_MARKDOWN)
        self.assertNotIn("sv-ttk", USER_MANUAL_MARKDOWN.lower())
        self.assertNotIn("dark mode", USER_MANUAL_MARKDOWN.lower())

    def test_committed_markdown_manual_matches_app(self) -> None:
        docs = PACKAGE_ROOT.parent.parent / "docs" / "USER_MANUAL.md"
        self.assertTrue(docs.is_file(), f"missing {docs}")
        self.assertEqual(
            docs.read_text(encoding="utf-8"),
            USER_MANUAL_MARKDOWN,
            "docs/USER_MANUAL.md is out of sync with help_content.py",
        )

    def test_callback_exception_routes_to_logger(self) -> None:
        logger = mock.Mock()
        app = SimpleNamespace(logger=logger)
        try:
            raise ValueError("boom")
        except ValueError as exc:
            LectureConverterApp._report_callback_exception(
                app, type(exc), exc, exc.__traceback__
            )
        logger.error.assert_called_once()
        self.assertIn(
            "Unhandled Tkinter callback exception",
            str(logger.error.call_args.args[0]),
        )

    def test_committed_html_manual_matches_app(self) -> None:
        docs = PACKAGE_ROOT.parent.parent / "docs" / "user_manual.html"
        self.assertTrue(docs.is_file(), f"missing {docs}")
        self.assertEqual(
            docs.read_text(encoding="utf-8"),
            markdown_to_html(USER_MANUAL_MARKDOWN),
            "docs/user_manual.html is out of sync with help_content.py",
        )

    def test_markdown_to_html_renders_structure(self) -> None:
        html = markdown_to_html("# Title\n\nSome **bold** text.\n\n- one\n- two\n")
        self.assertIn("<h1>Title</h1>", html)
        self.assertIn("<strong>bold</strong>", html)
        self.assertIn("<li>one</li>", html)

    def test_manual_headings_feed_the_table_of_contents(self) -> None:
        headings = manual_headings(USER_MANUAL_MARKDOWN)
        titles = [title for _level, title, _line in headings]
        self.assertIn("Manual conversion", titles)
        self.assertIn("Navigation and log dock", titles)
        self.assertTrue(all(level >= 1 for level, _t, _l in headings))


if __name__ == "__main__":
    unittest.main()
