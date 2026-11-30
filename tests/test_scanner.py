"""Tests for WAV/MP3 scanning, rename detection, Bug #3/#4 fixes, and cancellation."""

from __future__ import annotations

import os
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from chapelsound.db import LectureIndexDB
from chapelsound.models import ConversionOptions
from chapelsound.scanner import is_cache_valid, scan_wav_files_into_index
from tests.conftest import create_minimal_mp3, create_test_wav, make_test_logger


class TestScanner(unittest.TestCase):
    def test_renamed_wav_only_survives_across_scans(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            wav1 = create_test_wav(src / "lecture1.wav")
            mp3_1 = create_minimal_mp3(src / "lecture1.mp3")
            # Ensure mp3 is newer than wav
            now = time.time()
            os.utime(wav1, (now - 10, now - 10))
            os.utime(mp3_1, (now, now))

            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(source_path=src, output_path=None)
            ui_q: queue.Queue[tuple] = queue.Queue()
            cancel = threading.Event()

            # Scan 1 indexes original WAV + pre-existing MP3
            scan_wav_files_into_index(opts, db, make_test_logger(), ui_q, cancel)

            # Rename only the WAV
            wav2 = src / "lecture1_renamed.wav"
            wav1.rename(wav2)

            # Scan 2 detects renamed_wav_only
            summary2 = scan_wav_files_into_index(
                opts, db, make_test_logger(), ui_q, cancel
            )
            self.assertEqual(summary2["renamed"], 1)
            rec2 = db.get_record(str(wav2.resolve()))
            assert rec2 is not None
            self.assertEqual(rec2["file_state"], "renamed_wav_only")
            self.assertEqual(rec2["old_mp3_path"], str(mp3_1.resolve()))

            # Scan 3 keeps renamed_wav_only state cleanly
            scan_wav_files_into_index(opts, db, make_test_logger(), ui_q, cancel)
            rec3 = db.get_record(str(wav2.resolve()))
            assert rec3 is not None
            self.assertEqual(rec3["file_state"], "renamed_wav_only")

    def test_bug3_pending_gains_external_mp3_before_scan2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            wav = create_test_wav(src / "talk.wav")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(
                source_path=src, output_path=None, preset_id="lecture"
            )
            ui_q: queue.Queue[tuple] = queue.Queue()
            cancel = threading.Event()

            # Scan 1: no MP3 yet -> pending
            scan_wav_files_into_index(opts, db, make_test_logger(), ui_q, cancel)
            r1 = db.get_record(str(wav.resolve()))
            assert r1 is not None
            self.assertEqual(r1["status"], "pending")

            # External MP3 added that is newer than WAV
            mp3 = create_minimal_mp3(src / "talk.mp3")
            now = time.time()
            os.utime(wav, (now - 20, now - 20))
            os.utime(mp3, (now, now))

            scan_wav_files_into_index(opts, db, make_test_logger(), ui_q, cancel)
            r2 = db.get_record(str(wav.resolve()))
            assert r2 is not None
            self.assertEqual(r2["encode_profile"], "external")
            self.assertEqual(r2["preset_name"], "(Pre-existing)")
            self.assertEqual(r2["status"], "skipped")

            # Now make external MP3 older than WAV -> should revert to pending
            os.utime(mp3, (now - 30, now - 30))
            scan_wav_files_into_index(opts, db, make_test_logger(), ui_q, cancel)
            r3 = db.get_record(str(wav.resolve()))
            assert r3 is not None
            self.assertEqual(r3["status"], "pending")

    def test_bug4_is_cache_valid_cloud_parity_for_external_and_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mp3 = create_minimal_mp3(root / "a.mp3")
            wav_mtime_ns = mp3.stat().st_mtime_ns + 10_000_000_000

            # Local older MP3 -> invalid cache
            self.assertFalse(
                is_cache_valid(
                    None, 100, wav_mtime_ns, "abc", mp3, "external", force=False
                )
            )
            # Cloud-only MP3 -> valid cache (must not trigger download/reconvert)
            with mock.patch("chapelsound.scanner.is_cloud_only_stat", return_value=True):
                self.assertTrue(
                    is_cache_valid(
                        None, 100, wav_mtime_ns, "abc", mp3, "external", force=False
                    )
                )
                self.assertTrue(
                    is_cache_valid(
                        {"encode_profile": "external"},
                        100,
                        wav_mtime_ns,
                        "abc",
                        mp3,
                        "fmt=mp3",
                        force=False,
                    )
                )

    def test_scan_cancellation_leaves_no_orphan_moved_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            w1 = create_test_wav(src / "a.wav")
            create_test_wav(src / "b.wav")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(source_path=src, output_path=None)
            ui_q: queue.Queue[tuple] = queue.Queue()

            # Pre-populate moved candidate that would be missing
            db.upsert_record(
                {
                    "wav_path": str((src / "old_missing.wav").resolve()),
                    "rel_key": "old_missing.wav",
                    "mp3_path": str((src / "old_missing.mp3").resolve()),
                    "wav_size": w1.stat().st_size,
                    "wav_checksum": "deadbeef",
                    "status": "converted",
                }
            )

            cancel = threading.Event()
            cancel.set()
            scan_wav_files_into_index(opts, db, make_test_logger(), ui_q, cancel)
            moved = [r for r in db.list_records() if r.get("status") == "moved"]
            self.assertEqual(moved, [])


if __name__ == "__main__":
    unittest.main()
