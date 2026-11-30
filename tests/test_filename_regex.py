"""Tests for the shared source-filename regex helper."""

from __future__ import annotations

from datetime import datetime
import unittest

from chapelsound.filename_regex import (
    DEFAULT_SOURCE_FILENAME_REGEX,
    parse_source_filename,
    validate_source_regex,
)


class TestFilenameRegex(unittest.TestCase):
    def test_default_pattern_parses_separators_case_and_extension(self) -> None:
        fallback = datetime(2026, 5, 10, 14, 22).timestamp()
        for name, expected in (
            ("REC20260102_093015.wav", datetime(2026, 1, 2, 9, 30, 15)),
            ("rec20260717-101500.WAV", datetime(2026, 7, 17, 10, 15, 0)),
            ("REC20261118093000.wav", datetime(2026, 11, 18, 9, 30, 0)),
        ):
            parsed = parse_source_filename(name, DEFAULT_SOURCE_FILENAME_REGEX, fallback)
            self.assertTrue(parsed.matched, name)
            self.assertFalse(parsed.date_from_mtime, name)
            self.assertEqual(parsed.recorded_at, expected, name)

    def test_invalid_names_fall_back_to_mtime(self) -> None:
        fallback = datetime(2026, 5, 10, 14, 22).timestamp()
        for name in ("VoiceNote_01.wav", "REC20260230_093000.wav"):
            parsed = parse_source_filename(name, DEFAULT_SOURCE_FILENAME_REGEX, fallback)
            self.assertFalse(parsed.matched, name)
            self.assertTrue(parsed.date_from_mtime, name)
            self.assertEqual(parsed.recorded_at, datetime.fromtimestamp(fallback))

    def test_validate_accepts_date_time_or_parts(self) -> None:
        self.assertIsNone(
            validate_source_regex(r"^REC(?P<date>\d{8})_(?P<time>\d{6})\.wav$")
        )
        self.assertIsNone(
            validate_source_regex(
                r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\.wav$"
            )
        )

    def test_validate_rejects_missing_groups_and_bad_regex(self) -> None:
        self.assertIn("named groups", validate_source_regex(r"^REC\d+\.wav$") or "")
        self.assertIn("invalid", validate_source_regex(r"^(unclosed") or "")

    def test_custom_named_parts(self) -> None:
        parsed = parse_source_filename(
            "2026-11-30_09-30-00.wav",
            r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})_"
            r"(?P<hour>\d{2})-(?P<minute>\d{2})-(?P<second>\d{2})\.wav$",
        )
        self.assertTrue(parsed.matched)
        self.assertEqual(parsed.recorded_at, datetime(2026, 11, 30, 9, 30, 0))


if __name__ == "__main__":
    unittest.main()
