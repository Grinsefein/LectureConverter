"""Tests for the lightweight background index change detector."""

from __future__ import annotations

import queue
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.conftest import make_test_logger

from chapelsound.background_index import detect_source_index_changes
from chapelsound.db import LectureIndexDB
from chapelsound.gui.app import LectureConverterApp
from chapelsound.models import ConversionOptions


class TestBackgroundIndexDetection(unittest.TestCase):
    def _db(self, root: Path) -> LectureIndexDB:
        return LectureIndexDB(
            root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
        )

    def _store_record(
        self,
        db: LectureIndexDB,
        wav: Path,
        checksum: str = "abc",
        status: str = "converted",
    ) -> None:
        st = wav.stat()
        db.upsert_record(
            {
                "wav_path": str(wav.resolve()),
                "rel_key": wav.name,
                "mp3_path": str(wav.with_suffix(".mp3").resolve()),
                "wav_size": st.st_size,
                "wav_mtime_ns": st.st_mtime_ns,
                "wav_checksum": checksum,
                "status": status,
                "file_state": "ok",
            }
        )

    def test_detects_new_changed_unhashed_missing_and_restored(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            wav = source / "Jan02_hour1_Test_01.wav"
            wav.write_bytes(b"first")
            db = self._db(root)
            logger = make_test_logger("background")

            reasons = detect_source_index_changes(source, db, logger)
            self.assertEqual(len(reasons), 1)
            self.assertTrue(reasons[0].startswith("new:"))

            self._store_record(db, wav)
            self.assertEqual(
                detect_source_index_changes(source, db, logger), []
            )

            wav.write_bytes(b"second-larger")
            reasons = detect_source_index_changes(source, db, logger)
            self.assertEqual(len(reasons), 1)
            self.assertTrue(reasons[0].startswith("changed:"))

            self._store_record(db, wav, checksum="")
            reasons = detect_source_index_changes(source, db, logger)
            self.assertEqual(len(reasons), 1)
            self.assertTrue(reasons[0].startswith("unhashed:"))

            wav.unlink()
            reasons = detect_source_index_changes(source, db, logger)
            self.assertEqual(len(reasons), 1)
            self.assertTrue(reasons[0].startswith("missing:"))

            record = db.get_record(str(wav.resolve()))
            assert record is not None
            record["status"] = "missing"
            record["file_state"] = "missing"
            db.upsert_record(record)
            self.assertEqual(
                detect_source_index_changes(source, db, logger), []
            )

            wav.write_bytes(b"restored")
            reasons = detect_source_index_changes(source, db, logger)
            self.assertEqual(len(reasons), 1)
            self.assertTrue(reasons[0].startswith("restored:"))

    def test_ignores_records_outside_source_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            other = root / "other"
            other.mkdir()
            outside = other / "outside.wav"
            outside.write_bytes(b"outside")
            db = self._db(root)
            self._store_record(db, outside, status="pending")
            outside.unlink()

            self.assertEqual(
                detect_source_index_changes(
                    source, db, make_test_logger("background")
                ),
                [],
            )

    def test_background_cycle_indexes_new_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            (source / "Jan02_hour1_Test_01.wav").write_bytes(b"RIFFxxxxWAVEfmt ")
            db = self._db(root)
            fake = SimpleNamespace(
                db=db,
                logger=make_test_logger("background"),
                _background_cancel_event=threading.Event(),
                _background_queue=queue.Queue(),
            )
            options = ConversionOptions(source_path=source, output_path=None)

            LectureConverterApp._run_background_cycle(fake, options, source)

            messages = []
            while not fake._background_queue.empty():
                messages.append(fake._background_queue.get_nowait())
            kinds = [m[0] for m in messages]
            self.assertIn("background_changes", kinds)
            done = next(m for m in messages if m[0] == "background_scan_done")
            self.assertFalse(done[2])
            self.assertEqual(done[1]["indexed"], 1)
            self.assertEqual(len(db.list_records()), 1)

    def test_unreadable_source_root_is_not_reported_as_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            db = self._db(root)
            with mock.patch.object(
                Path, "resolve", side_effect=OSError("permission denied")
            ):
                reasons = detect_source_index_changes(
                    source, db, make_test_logger("background")
                )
            self.assertEqual(len(reasons), 1)
            self.assertTrue(reasons[0].startswith("inaccessible:"))

    def test_background_cycle_reports_database_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "source"
            source.mkdir()
            (source / "Jan02_hour1_Test_01.wav").write_bytes(b"RIFFxxxxWAVEfmt ")

            class BrokenDB:
                def get_records_map(self) -> dict[str, dict[str, object]]:
                    raise sqlite3.OperationalError("database is locked")

            fake = SimpleNamespace(
                db=BrokenDB(),
                logger=make_test_logger("background"),
                _background_cancel_event=threading.Event(),
                _background_queue=queue.Queue(),
            )
            options = ConversionOptions(source_path=source, output_path=None)

            LectureConverterApp._run_background_cycle(fake, options, source)

            messages = []
            while not fake._background_queue.empty():
                messages.append(fake._background_queue.get_nowait())
            self.assertEqual([m[0] for m in messages], ["background_cycle_error"])

    def test_drain_continues_after_a_message_handler_error(self) -> None:
        log_queue: queue.Queue[tuple] = queue.Queue()
        log_queue.put(("background_scan_done", {"indexed": 1}, False))
        log_queue.put(("background_cycle_clean",))
        logger = mock.Mock()
        fake = SimpleNamespace(
            _background_queue=log_queue,
            _background_thread=object(),
            _background_next_scan_at=0.0,
            _background_interval_seconds=lambda: 30,
            logger=logger,
            refresh_index_table=mock.Mock(side_effect=RuntimeError("boom")),
        )

        LectureConverterApp._drain_background_results(fake)

        self.assertTrue(log_queue.empty())
        logger.exception.assert_called_once()

