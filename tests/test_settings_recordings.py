"""Settings round-trip tests for the Recordings-first shell."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import tempfile
import unittest

from chapelsound.config import default_settings, load_settings, save_settings


class TestRecordingSettings(unittest.TestCase):
    def setUp(self) -> None:
        self.logger = logging.getLogger("test-recordings-settings")
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "settings.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_new_keys_have_safe_defaults(self) -> None:
        defaults = default_settings()
        self.assertEqual(defaults["nav_section"], "recordings")
        self.assertTrue(defaults["recordings_auto_scan"])
        self.assertTrue(defaults["recordings_auto_refresh"])
        self.assertFalse(defaults["recordings_auto_run"])
        self.assertFalse(defaults["recordings_delete_sources"])
        self.assertTrue(defaults["recordings_build_archive"])
        self.assertFalse(defaults["log_dock_open"])
        self.assertEqual(defaults["library_page_size"], 50)
        self.assertEqual(defaults["library_columns"], [])
        self.assertNotIn("theme", defaults)

    def test_old_convert_tab_migrates_to_convert_screen(self) -> None:
        self.path.write_text(
            json.dumps({"active_tab": "convert", "theme": "dark"}),
            encoding="utf-8",
        )
        settings = load_settings(self.path, self.logger)
        self.assertEqual(settings["nav_section"], "convert")
        self.assertNotIn("theme", settings)

    def test_old_library_and_settings_tabs_migrate(self) -> None:
        for tab in ("library", "settings"):
            self.path.write_text(
                json.dumps({"active_tab": tab}),
                encoding="utf-8",
            )
            settings = load_settings(self.path, self.logger)
            self.assertEqual(settings["nav_section"], tab)

        self.path.write_text(json.dumps({"active_tab": "log"}), encoding="utf-8")
        settings = load_settings(self.path, self.logger)
        self.assertEqual(settings["nav_section"], "recordings")

    def test_saved_nav_section_round_trips(self) -> None:
        settings = default_settings()
        settings["nav_section"] = "tools"
        settings["recordings_auto_run"] = True
        settings["log_dock_open"] = True
        save_settings(self.path, settings, self.logger)

        loaded = load_settings(self.path, self.logger)
        self.assertEqual(loaded["nav_section"], "tools")
        self.assertTrue(loaded["recordings_auto_run"])
        self.assertTrue(loaded["log_dock_open"])

    def test_library_page_size_and_columns_round_trip(self) -> None:
        settings = default_settings()
        settings["library_page_size"] = 100
        settings["library_columns"] = ["rel_key", "status", "notes"]
        save_settings(self.path, settings, self.logger)

        loaded = load_settings(self.path, self.logger)
        self.assertEqual(loaded["library_page_size"], 100)
        self.assertEqual(
            loaded["library_columns"], ["rel_key", "status", "notes"]
        )


if __name__ == "__main__":
    unittest.main()
