"""Tests for SQLite LectureIndexDB schema migration, Album Sets CRUD, and MP3 sync."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from chapelsound.db import LectureIndexDB
from chapelsound.models import AlbumSet
from tests.conftest import make_test_logger


class TestLectureIndexDB(unittest.TestCase):
    def test_legacy_schema_migration_adds_new_columns_and_album_sets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.sqlite"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE lectures (
                    wav_path TEXT PRIMARY KEY,
                    rel_key TEXT NOT NULL,
                    mp3_path TEXT NOT NULL,
                    wav_size INTEGER NOT NULL DEFAULT 0,
                    wav_mtime_ns INTEGER NOT NULL DEFAULT 0,
                    wav_checksum TEXT NOT NULL DEFAULT '',
                    mp3_size INTEGER,
                    mp3_checksum TEXT NOT NULL DEFAULT '',
                    encode_profile TEXT NOT NULL DEFAULT '',
                    preset_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    availability TEXT NOT NULL DEFAULT 'local',
                    file_state TEXT NOT NULL DEFAULT 'new',
                    previous_wav_path TEXT NOT NULL DEFAULT '',
                    old_mp3_path TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    last_error TEXT,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                INSERT INTO lectures (wav_path, rel_key, mp3_path, status)
                VALUES ('/w/a.wav', 'a.wav', '/m/a.mp3', 'converted')
                """
            )
            conn.commit()
            conn.close()

            db = LectureIndexDB(db_path, make_test_logger(), journal_mode="DELETE")
            rec = db.get_record("/w/a.wav")
            self.assertIsNotNone(rec)
            assert rec is not None
            self.assertEqual(rec["set_id"], "")
            self.assertEqual(rec["meta_summary"], "")
            # Archive columns are back-filled for legacy WAV-only rows.
            self.assertEqual(rec["flac_path"], "")
            self.assertEqual(rec["source_kind"], "wav")
            self.assertEqual(rec["archive_state"], "")

            # Album sets table must exist and support CRUD
            aset = AlbumSet(
                set_id="set1",
                name="Romans Study",
                term="Fall Term 2026",
                default_speaker="Pastor John",
                custom_tags={"ROOM": "Chapel"},
            )
            db.upsert_album_set(aset)
            loaded = db.get_album_set("set1")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.name, "Romans Study")
            self.assertEqual(loaded.term, "Fall Term 2026")
            self.assertEqual(loaded.custom_tags, {"ROOM": "Chapel"})

            self.assertEqual(len(db.list_album_sets()), 1)
            self.assertEqual(db.delete_album_set("set1"), 1)
            self.assertEqual(db.list_album_sets(), [])

    def test_update_records_for_mp3_clears_mp3_altered_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LectureIndexDB(
                Path(td) / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.upsert_record(
                {
                    "wav_path": "/w/a.wav",
                    "rel_key": "a.wav",
                    "mp3_path": "/m/a.mp3",
                    "status": "converted",
                    "file_state": "mp3_altered",
                    "mp3_size": 100,
                    "mp3_checksum": "oldsum",
                }
            )
            updated = db.update_records_for_mp3(
                "/m/a.mp3",
                250,
                "newsum",
                set_id="s1",
                meta_summary="Fall Term | Romans",
            )
            self.assertEqual(len(updated), 1)
            rec = db.get_record("/w/a.wav")
            assert rec is not None
            self.assertEqual(rec["mp3_size"], 250)
            self.assertEqual(rec["mp3_checksum"], "newsum")
            self.assertEqual(rec["file_state"], "ok")
            self.assertEqual(rec["set_id"], "s1")
            self.assertEqual(rec["meta_summary"], "Fall Term | Romans")

    def test_rekey_record_moves_source_from_wav_to_flac(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LectureIndexDB(
                Path(td) / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.upsert_record(
                {
                    "wav_path": "/w/a.wav",
                    "rel_key": "a.wav",
                    "mp3_path": "/m/a.mp3",
                    "status": "converted",
                    "wav_size": 1000,
                    "wav_checksum": "wavsum",
                }
            )
            record = db.get_record("/w/a.wav")
            assert record is not None
            rekeyed = db.rekey_record(
                "/w/a.wav",
                {
                    **record,
                    "wav_path": "/w/a.flac",
                    "rel_key": "a.flac",
                    "source_kind": "flac",
                    "flac_path": "/w/a.flac",
                    "flac_size": 900,
                    "flac_checksum": "flacsum",
                    "archive_state": "ok",
                    "previous_wav_path": "/w/a.wav",
                },
            )
            self.assertEqual(rekeyed["wav_path"], "/w/a.flac")
            self.assertIsNone(db.get_record("/w/a.wav"))
            moved = db.get_record("/w/a.flac")
            assert moved is not None
            self.assertEqual(moved["source_kind"], "flac")
            self.assertEqual(moved["flac_size"], 900)
            self.assertEqual(moved["previous_wav_path"], "/w/a.wav")

    def test_delete_missing_and_moved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LectureIndexDB(
                Path(td) / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.batch_upsert(
                [
                    {
                        "wav_path": "/w/ok.wav",
                        "rel_key": "ok.wav",
                        "mp3_path": "/m/ok.mp3",
                        "status": "converted",
                    },
                    {
                        "wav_path": "/w/m1.wav",
                        "rel_key": "m1.wav",
                        "mp3_path": "/m/m1.mp3",
                        "status": "missing",
                    },
                    {
                        "wav_path": "/w/m2.wav",
                        "rel_key": "m2.wav",
                        "mp3_path": "/m/m2.mp3",
                        "status": "moved",
                    },
                ]
            )
            removed = db.delete_missing_and_moved()
            self.assertEqual(removed, 2)
            self.assertEqual(len(db.list_records()), 1)

    def test_namer_needs_editing_queue_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LectureIndexDB(
                Path(td) / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            self.assertEqual(db.list_namer_edit_keys(), set())

            db.upsert_namer_edit("file|1|2", "/src/file.wav", "join with part 2")
            self.assertEqual(db.list_namer_edit_keys(), {"file|1|2"})
            self.assertEqual(
                db.namer_edit_map_by_path(),
                {"/src/file.wav": "join with part 2"},
            )
            entry = db.namer_edit_map()["file|1|2"]
            self.assertEqual(entry["source_path"], "/src/file.wav")
            self.assertEqual(entry["note"], "join with part 2")

            db.upsert_namer_edit("file|1|2", "/src/file.wav", "updated note")
            self.assertEqual(
                db.namer_edit_map()["file|1|2"]["note"], "updated note"
            )
            self.assertEqual(db.remove_namer_edit("file|1|2"), 1)
            self.assertEqual(db.list_namer_edit_keys(), set())


    def test_invalid_album_set_custom_tags_json_falls_back_to_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LectureIndexDB(
                Path(td) / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.upsert_album_set(AlbumSet(set_id="broken", name="Broken"))
            conn = sqlite3.connect(str(db.db_path))
            try:
                conn.execute(
                    "UPDATE album_sets SET custom_tags_json = ? WHERE set_id = ?",
                    ("{not valid json", "broken"),
                )
                conn.commit()
            finally:
                conn.close()

            loaded = db.get_album_set("broken")
            assert loaded is not None
            self.assertEqual(loaded.custom_tags, {})


if __name__ == "__main__":
    unittest.main()
