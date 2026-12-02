"""Guard the native-only Tkinter look.

ChapelSound intentionally uses only the standard library GUI stack and the
platform's default ttk theme.  This test keeps third-party theming helpers and
hand-rolled colours/fonts from creeping back into the GUI package.
"""

from __future__ import annotations

from pathlib import Path
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parent.parent / "src" / "chapelsound"
GUI_ROOT = PACKAGE_ROOT / "gui"

FORBIDDEN_SNIPPETS = (
    "sv_ttk",
    "sv-ttk",
    "theme_use(",
    "style.configure(",
    "style.map(",
    'foreground="#',
    'background="#',
    "font=(",
    'style="',
)


class TestNoCustomGuiStyling(unittest.TestCase):
    def test_gui_has_no_custom_styling(self) -> None:
        failures: list[str] = []
        for path in sorted(GUI_ROOT.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for lineno, line in enumerate(source.splitlines(), start=1):
                for snippet in FORBIDDEN_SNIPPETS:
                    if snippet in line:
                        failures.append(
                            f"{path.relative_to(PACKAGE_ROOT)}:{lineno}: "
                            f"forbidden {snippet!r}"
                        )
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
