"""Tests for source filename tagging and Auto Namer metadata derivation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import unittest

from chapelsound.autotag import (
    metadata_from_planned_file,
    metadata_from_source_path,
    merge_metadata,
)
from chapelsound.models import AudioMetadata
from chapelsound.namer.models import PlannedFile


class TestAutoTag(unittest.TestCase):
    def test_metadata_from_source_path(self) -> None:
        path = Path("REC20260102_093000.wav")
        meta = metadata_from_source_path(path)
        self.assertEqual(meta.title, "REC20260102_093000")
        self.assertEqual(meta.datetime_str, "2026-01-02 09:30:00")

    def test_metadata_from_planned_file_lecture(self) -> None:
        row = PlannedFile(
            source_path=Path("a.wav"),
            old_name="a.wav",
            source_key="a.wav",
            size=100,
            mtime_ns=123000,
            duration_seconds=1200.0,
            recorded_at=datetime(2026, 1, 2, 9, 30, 0),
            filename_matched=True,
            date_from_mtime=False,
            rec_type="L",
            series="Knowing The Way",
            cross_week=False,
            hour=1,
            hour_uncertain=False,
            series_index=3,
            description="Intro",
            testimony_name="",
            archive_immediately=False,
            delete_unused=False,
            generated_rel_path="w01/file.wav",
            edited_rel_path="w01 Knowing The Way/Jan02_hour1_KnowingTheWay_03_Intro.wav",
        )
        meta = metadata_from_planned_file(row)
        self.assertEqual(meta.title, "Intro")
        self.assertEqual(meta.album, "Knowing The Way")
        self.assertEqual(meta.series, "Knowing The Way")
        self.assertEqual(meta.lecture_hour, "Hour 1")
        self.assertEqual(meta.track_number, "03")
        self.assertEqual(meta.genre, "Lecture")

    def test_merge_metadata_prefers_base(self) -> None:
        base = AudioMetadata(title="Custom Title", speaker="John")
        auto = AudioMetadata(title="Auto Title", speaker="Auto Speaker", album="Series A")
        merged = merge_metadata(base, auto)
        self.assertEqual(merged.title, "Custom Title")
        self.assertEqual(merged.speaker, "John")
        self.assertEqual(merged.album, "Series A")


if __name__ == "__main__":
    unittest.main()
