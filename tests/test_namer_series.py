"""Tests for cascading lecture-series rename across folders, files, tags, and DB."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from chapelsound.db import LectureIndexDB
from chapelsound.metadata import read_audio_metadata, write_audio_metadata
from chapelsound.models import AudioMetadata, NamerSeries
from chapelsound.namer.series import rename_series
from tests.conftest import create_minimal_mp3, make_test_logger


class TestNamerSeriesRename(unittest.TestCase):
    def _db(self, root: Path) -> LectureIndexDB:
        return LectureIndexDB(
            root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
        )

    def _seed_record(
        self, db: LectureIndexDB, wav: Path, mp3: Path
    ) -> None:
        db.upsert_record(
            {
                "wav_path": str(wav.resolve()),
                "rel_key": wav.name,
                "mp3_path": str(mp3.resolve()),
                "status": "converted",
                "file_state": "ok",
            }
        )

    def test_rename_folder_file_and_rekey_db(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec = root / "rec"
            series_dir = rec / "w01 Old Name"
            series_dir.mkdir(parents=True)
            wav = series_dir / "Jan02_hour1_OldName_01.wav"
            wav.write_bytes(b"wav")
            mp3 = series_dir / "Jan02_hour1_OldName_01.mp3"
            create_minimal_mp3(mp3)
            db = self._db(root)
            self._seed_record(db, wav, mp3)

            result = rename_series(
                rec,
                "Old Name",
                "New Name",
                retag_audio=False,
                db=db,
                logger=make_test_logger("series"),
            )

            self.assertTrue(result.ok, result.errors)
            new_dir = rec / "w01 New Name"
            self.assertTrue(new_dir.is_dir())
            self.assertFalse(series_dir.exists())
            new_wav = new_dir / "Jan02_hour1_NewName_01.wav"
            new_mp3 = new_dir / "Jan02_hour1_NewName_01.mp3"
            self.assertTrue(new_wav.is_file())
            self.assertTrue(new_mp3.is_file())
            self.assertEqual(result.db_records_updated, 1)
            record = db.get_record(str(new_wav.resolve()))
            assert record is not None
            self.assertEqual(record["mp3_path"], str(new_mp3.resolve()))

    def test_cross_week_folder_and_in_place_rename(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec = root / "rec"
            cross_dir = rec / "!Old Name"
            cross_dir.mkdir(parents=True)
            wav = cross_dir / "Jan02_hour1_OldName_01.wav"
            wav.write_bytes(b"wav")

            result = rename_series(
                rec,
                "Old Name",
                "New Name",
                retag_audio=False,
                logger=make_test_logger("series"),
            )

            self.assertTrue(result.ok, result.errors)
            self.assertTrue((rec / "!New Name" / "Jan02_hour1_NewName_01.wav").is_file())

            in_place = rec / "w03 Old Name"
            in_place.mkdir()
            (in_place / "Jan05_hour1_OldName_01.wav").write_bytes(b"wav")
            result2 = rename_series(
                rec,
                "Old Name",
                "New Name",
                rename_folders=False,
                retag_audio=False,
                logger=make_test_logger("series"),
            )
            self.assertTrue(result2.ok, result2.errors)
            self.assertTrue(in_place.is_dir())
            self.assertTrue((in_place / "Jan05_hour1_NewName_01.wav").is_file())
            self.assertFalse((in_place / "Jan05_hour1_OldName_01.wav").exists())

    def test_retag_mp3_and_update_series_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec = root / "rec"
            series_dir = rec / "w01 Old Name"
            series_dir.mkdir(parents=True)
            mp3 = series_dir / "Jan02_hour1_OldName_01.mp3"
            create_minimal_mp3(mp3)
            write_audio_metadata(
                mp3, AudioMetadata(album="Old Name", series="Old Name")
            )
            db = self._db(root)
            db.upsert_namer_series(
                NamerSeries(series_id="w01", week_number=1, name="Old Name")
            )

            result = rename_series(
                rec,
                "Old Name",
                "New Name",
                retag_audio=True,
                db=db,
                logger=make_test_logger("series"),
            )

            self.assertTrue(result.ok, result.errors)
            self.assertEqual(len(result.retagged_files), 1)
            new_mp3 = rec / "w01 New Name" / "Jan02_hour1_NewName_01.mp3"
            loaded = read_audio_metadata(new_mp3)
            self.assertEqual(loaded.album, "New Name")
            self.assertEqual(loaded.series, "New Name")
            self.assertEqual(db.namer_series_week_map(), {1: "New Name"})

    def test_collision_blocks_and_dry_run_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec = root / "rec"
            old_dir = rec / "w01 Old Name"
            old_dir.mkdir(parents=True)
            (old_dir / "Jan02_hour1_OldName_01.wav").write_bytes(b"wav")
            (rec / "w01 New Name").mkdir()

            blocked = rename_series(
                rec,
                "Old Name",
                "New Name",
                retag_audio=False,
                logger=make_test_logger("series"),
            )
            self.assertFalse(blocked.ok)
            self.assertTrue(old_dir.is_dir())
            self.assertFalse((rec / "w01 New Name" / "Jan02_hour1_NewName_01.wav").exists())
            (rec / "w01 New Name").rmdir()

            dry = rename_series(
                rec,
                "Old Name",
                "New Name",
                retag_audio=False,
                dry_run=True,
                logger=make_test_logger("series"),
            )
            self.assertTrue(dry.ok, dry.errors)
            self.assertTrue(old_dir.is_dir())
            self.assertFalse((rec / "w01 New Name" / "Jan02_hour1_NewName_01.wav").exists())
            self.assertTrue((old_dir / "Jan02_hour1_OldName_01.wav").is_file())
