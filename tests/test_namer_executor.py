"""Unit tests for Auto Namer execution, DB unused persistence, expiry, and settings."""

from __future__ import annotations

from datetime import date, datetime
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from chapelsound.config import load_settings, setup_logger
from chapelsound.db import LectureIndexDB
from chapelsound.namer.executor import execute_plan, expire_public_testimonies
from chapelsound.namer.models import NamerConfig
from chapelsound.namer.planner import plan_batch
from tests.conftest import make_test_logger


class TestNamerExecutor(unittest.TestCase):
    def test_execute_plan_copies_verifies_deletes_and_persists_unused(self) -> None:
        logger = make_test_logger("test_namer_exec")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            pub_t = root / "pub_testimony"
            arch_t = root / "arch_testimony"
            src.mkdir()
            db = LectureIndexDB(root / "index.sqlite", logger, journal_mode="DELETE")

            f_lec = src / "REC20260102_093000.wav"
            f_sun = src / "REC20260104_100000.wav"
            f_t_both = src / "REC20260102_110000.wav"
            f_t_arch = src / "REC20260103_110000.wav"
            f_unused = src / "other_unused.wav"
            f_delete_d = src / "delete_me.wav"

            f_lec.write_bytes(b"lecture-audio-data")
            f_sun.write_bytes(b"sunday-audio-data")
            f_t_both.write_bytes(b"testimony-both")
            f_t_arch.write_bytes(b"testimony-arch-only")
            f_unused.write_bytes(b"keep-unused")
            f_delete_d.write_bytes(b"delete-d-row")

            # Pre-existing collision in recordings_dir must never be overwritten
            existing_target = rec / "w01 UnknownSeries" / "Jan02_hour1_UnknownSeries_01.wav"
            existing_target.parent.mkdir(parents=True)
            existing_target.write_bytes(b"existing-do-not-overwrite")

            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=pub_t,
                testimony_archive_dir=arch_t,
                min_keep_seconds=0,
            )
            durations = {
                f_lec: 2400.0,
                f_sun: 2400.0,
                f_t_both: 300.0,
                f_t_arch: 300.0,
                f_unused: 2400.0,
                f_delete_d: 2400.0,
            }
            rows, _, _ = plan_batch(
                cfg,
                unused_keys=db.list_namer_unused_keys(),
                duration_provider=lambda p: durations[p],
                logger=logger,
            )
            by_name = {r.old_name: r for r in rows}
            # Force f_lec edited path to collide with existing_target
            by_name[f_lec.name].edited_rel_path = "w01 UnknownSeries/Jan02_hour1_UnknownSeries_01.wav"
            by_name[f_t_arch.name].archive_immediately = True
            by_name[f_delete_d.name].delete_unused = True

            stages: list[str] = []
            result = execute_plan(
                rows,
                cfg,
                delete_copied_sources=True,
                db=db,
                logger=logger,
                progress_callback=lambda _d, _t, label: stages.append(label),
            )

            self.assertEqual(result.error_count, 0)
            self.assertTrue(any(s.startswith("1/4 Rename") for s in stages))
            self.assertTrue(any(s.startswith("3/4 Verify") for s in stages))
            self.assertTrue(any(s.startswith("4/4 Delete") for s in stages))
            self.assertTrue(any(s.startswith("Delete marked file") for s in stages))
            self.assertTrue(any(s.startswith("Mark unused") for s in stages))
            self.assertEqual(result.copied_count, 4)
            self.assertEqual(result.unused_count, 1)
            self.assertEqual(result.deleted_count, 5)  # 4 copied + 1 D(Delete)

            # Original colliding file preserved untouched
            self.assertEqual(existing_target.read_bytes(), b"existing-do-not-overwrite")
            collided_copy = rec / "w01 UnknownSeries" / "Jan02_hour1_UnknownSeries_01 (2).wav"
            self.assertTrue(collided_copy.is_file())
            self.assertEqual(collided_copy.read_bytes(), b"lecture-audio-data")

            # Sunday service copied
            self.assertTrue((rec / "!SundayServices" / "Jan04_SundayServices.wav").is_file())

            # Testimony copied to both vs archive-only
            self.assertTrue((pub_t / "Jan02_Testimony_Unknown.wav").is_file())
            self.assertTrue((arch_t / "Jan02_Testimony_Unknown.wav").is_file())
            self.assertFalse((pub_t / "Jan03_Testimony_Unknown.wav").exists())
            self.assertTrue((arch_t / "Jan03_Testimony_Unknown.wav").is_file())

            # D(Unused) NOT deleted even though delete_copied_sources=True, and remembered in DB
            self.assertTrue(f_unused.is_file())
            self.assertFalse(f_delete_d.exists())
            unused_keys = db.list_namer_unused_keys()
            self.assertEqual(unused_keys, {by_name[f_unused.name].source_key})

            # Rescan remembers f_unused as D; switching it to L and executing unmarks it
            rows2, _, _ = plan_batch(
                cfg,
                unused_keys=db.list_namer_unused_keys(),
                duration_provider=lambda p: 2400.0,
                logger=logger,
            )
            self.assertEqual(len(rows2), 1)
            self.assertEqual(rows2[0].rec_type, "D")
            self.assertTrue(rows2[0].remembered_unused)

            rows2[0].rec_type = "L"
            rows2[0].edited_rel_path = "w01 ManualSeries/Jan02_hour1_ManualSeries_01.wav"
            res2 = execute_plan(rows2, cfg, delete_copied_sources=False, db=db, logger=logger)
            self.assertEqual(res2.error_count, 0)
            self.assertEqual(db.list_namer_unused_keys(), set())

    def test_needs_editing_row_is_skipped_and_source_kept(self) -> None:
        logger = make_test_logger("test_namer_needs_edit")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            wav = src / "REC20260102_093000.wav"
            wav.write_bytes(b"important-original-wav")
            db = LectureIndexDB(root / "idx.sqlite", logger, journal_mode="DELETE")
            cfg = NamerConfig(source_dir=src, recordings_dir=rec, min_keep_seconds=0)
            rows, _, _ = plan_batch(
                cfg, duration_provider=lambda _p: 2400.0, db=db
            )
            db.upsert_namer_edit(rows[0].source_key, str(wav), "join the parts")
            rows, _, _ = plan_batch(
                cfg, duration_provider=lambda _p: 2400.0, db=db
            )
            self.assertTrue(rows[0].needs_editing)

            res = execute_plan(
                rows, cfg, delete_copied_sources=True, logger=logger, db=db
            )
            self.assertTrue(wav.exists())
            self.assertEqual(res.copied_count, 0)
            self.assertEqual(res.deleted_count, 0)
            self.assertEqual(res.outcomes[0].action, "needs_editing")
            self.assertFalse((rec / rows[0].edited_rel_path).exists())

    def test_verification_failure_preserves_source(self) -> None:
        logger = make_test_logger("test_namer_verify_fail")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            wav = src / "REC20260102_093000.wav"
            wav.write_bytes(b"important-original-wav")
            cfg = NamerConfig(
                source_dir=src, recordings_dir=rec, min_keep_seconds=0
            )
            rows, _, _ = plan_batch(cfg, duration_provider=lambda _p: 2400.0)

            with mock.patch(
                "chapelsound.namer.executor.compute_sha256_cancellable",
                side_effect=["aaa", "bbb"],
            ):
                res = execute_plan(rows, cfg, delete_copied_sources=True, logger=logger)

            self.assertEqual(res.error_count, 1)
            self.assertEqual(res.copied_count, 0)
            self.assertTrue(wav.is_file())
            self.assertFalse((rec / "w01 UnknownSeries" / "Jan02_hour1_UnknownSeries_01.wav").exists())

    def test_expire_public_testimonies_requires_archive_copy_and_handles_year_boundary(self) -> None:
        logger = make_test_logger("test_namer_expiry")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pub_dir = root / "pub"
            arch_dir = root / "arch"
            pub_dir.mkdir()
            arch_dir.mkdir()

            # Dec 10 from 2025 (today is 2026-01-15 -> 36 days old > 30), HAS archive copy -> delete
            old_with_arch = pub_dir / "Dec10_Testimony_Alice.wav"
            old_with_arch.write_bytes(b"a")
            (arch_dir / "Dec10_Testimony_Alice.wav").write_bytes(b"a")
            dec_ts = datetime(2025, 12, 10, 12, 0).timestamp()
            os.utime(old_with_arch, (dec_ts, dec_ts))

            # Dec 10 without archive copy -> MUST KEEP
            old_no_arch = pub_dir / "Dec10_Testimony_Bob.wav"
            old_no_arch.write_bytes(b"b")
            os.utime(old_no_arch, (dec_ts, dec_ts))

            # Jan 05 2026 (10 days old <= 30) with archive copy -> MUST KEEP
            recent = pub_dir / "Jan05_Testimony_Carol.wav"
            recent.write_bytes(b"c")
            (arch_dir / "Jan05_Testimony_Carol.wav").write_bytes(b"c")
            jan_ts = datetime(2026, 1, 5, 12, 0).timestamp()
            os.utime(recent, (jan_ts, jan_ts))

            res = expire_public_testimonies(
                pub_dir,
                arch_dir,
                days=30,
                today=date(2026, 1, 15),
                logger=logger,
            )

            self.assertEqual(res.deleted_files, (old_with_arch,))
            self.assertEqual(res.skipped_no_archive, (old_no_arch,))
            self.assertEqual(res.errors, ())
            self.assertFalse(old_with_arch.exists())
            self.assertTrue(old_no_arch.is_file())
            self.assertTrue(recent.is_file())

    def test_expire_supports_flac_public_and_wav_to_flac_archive_and_dry_run(self) -> None:
        logger = make_test_logger("test_namer_expiry_flac")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pub_dir = root / "pub"
            arch_dir = root / "arch"
            pub_dir.mkdir()
            arch_dir.mkdir()

            # Public FLAC with matching archive FLAC -> deletable.
            flac_public = pub_dir / "Dec10_Testimony_Alice.flac"
            flac_public.write_bytes(b"flac")
            (arch_dir / "Dec10_Testimony_Alice.flac").write_bytes(b"flac")
            dec_ts = datetime(2025, 12, 10, 12, 0).timestamp()
            os.utime(flac_public, (dec_ts, dec_ts))

            # Public WAV whose archive is the verified FLAC master -> deletable.
            wav_public = pub_dir / "Dec11_Testimony_Bob.wav"
            wav_public.write_bytes(b"wav")
            (arch_dir / "Dec11_Testimony_Bob.flac").write_bytes(b"flac")
            dec11_ts = datetime(2025, 12, 11, 12, 0).timestamp()
            os.utime(wav_public, (dec11_ts, dec11_ts))

            # MP3 with only a WAV archive -> not a matching pair, keep.
            mp3_public = pub_dir / "Dec12_Testimony_Carol.mp3"
            mp3_public.write_bytes(b"mp3")
            (arch_dir / "Dec12_Testimony_Carol.wav").write_bytes(b"wav")
            os.utime(mp3_public, (dec_ts, dec_ts))

            dry = expire_public_testimonies(
                pub_dir,
                arch_dir,
                days=30,
                today=date(2026, 1, 15),
                logger=logger,
                dry_run=True,
            )
            self.assertEqual(set(dry.preview_files), {flac_public, wav_public})
            self.assertEqual(dry.deleted_files, ())
            self.assertTrue(flac_public.is_file())
            self.assertTrue(wav_public.is_file())

            res = expire_public_testimonies(
                pub_dir,
                arch_dir,
                days=30,
                today=date(2026, 1, 15),
                logger=logger,
            )
            self.assertEqual(set(res.deleted_files), {flac_public, wav_public})
            self.assertEqual(res.skipped_no_archive, (mp3_public,))
            self.assertFalse(flac_public.exists())
            self.assertFalse(wav_public.exists())
            self.assertTrue(mp3_public.is_file())

    def test_expire_requires_verified_archive_when_indexed(self) -> None:
        logger = make_test_logger("test_namer_expiry_verified")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pub_dir = root / "pub"
            arch_dir = root / "arch"
            pub_dir.mkdir()
            arch_dir.mkdir()
            db = LectureIndexDB(root / "idx.sqlite", logger, journal_mode="DELETE")
            dec_ts = datetime(2025, 12, 10, 12, 0).timestamp()

            def public(name: str) -> Path:
                path = pub_dir / name
                path.write_bytes(b"public")
                os.utime(path, (dec_ts, dec_ts))
                return path

            def archive(name: str, data: bytes = b"archive") -> Path:
                path = arch_dir / name
                path.write_bytes(data)
                os.utime(path, (dec_ts, dec_ts))
                return path

            # Verified archive record -> deletable.
            verified_public = public("Dec10_Testimony_Alice.flac")
            verified_archive = archive("Dec10_Testimony_Alice.flac")
            db.upsert_record(
                {
                    "wav_path": str(verified_archive),
                    "rel_key": verified_archive.name,
                    "mp3_path": "",
                    "status": "converted",
                    "archive_state": "ok",
                    "flac_size": verified_archive.stat().st_size,
                }
            )

            # Failed archive record -> keep even though the file exists.
            failed_public = public("Dec10_Testimony_Bob.flac")
            failed_archive = archive("Dec10_Testimony_Bob.flac")
            db.upsert_record(
                {
                    "wav_path": str(failed_archive),
                    "rel_key": failed_archive.name,
                    "mp3_path": "",
                    "status": "failed",
                    "archive_state": "lossless_failed",
                    "flac_size": failed_archive.stat().st_size,
                }
            )

            # Verified state but stale size -> keep.
            stale_public = public("Dec10_Testimony_Carol.flac")
            stale_archive = archive("Dec10_Testimony_Carol.flac")
            db.upsert_record(
                {
                    "wav_path": str(stale_archive),
                    "rel_key": stale_archive.name,
                    "mp3_path": "",
                    "status": "converted",
                    "archive_state": "ok",
                    "flac_size": stale_archive.stat().st_size + 5,
                }
            )

            preview = expire_public_testimonies(
                pub_dir,
                arch_dir,
                days=30,
                today=date(2026, 1, 15),
                logger=logger,
                dry_run=True,
                db=db,
            )
            self.assertEqual(preview.preview_files, (verified_public,))
            self.assertEqual(preview.deleted_files, ())

            res = expire_public_testimonies(
                pub_dir,
                arch_dir,
                days=30,
                today=date(2026, 1, 15),
                logger=logger,
                db=db,
            )
            self.assertEqual(res.deleted_files, (verified_public,))
            self.assertFalse(verified_public.exists())
            self.assertTrue(failed_public.is_file())
            self.assertTrue(stale_public.is_file())

    def test_expire_public_testimonies_fails_closed_when_index_is_unreadable(self) -> None:
        logger = make_test_logger("test_namer_expiry_index_error")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pub_dir = root / "pub"
            arch_dir = root / "arch"
            pub_dir.mkdir()
            arch_dir.mkdir()
            public = pub_dir / "Dec10_Testimony_Alice.wav"
            public.write_bytes(b"public")
            (arch_dir / public.name).write_bytes(b"archive")
            dec_ts = datetime(2025, 12, 10, 12, 0).timestamp()
            os.utime(public, (dec_ts, dec_ts))

            class BrokenDB:
                def get_record(self, key: str) -> dict[str, object] | None:
                    raise sqlite3.OperationalError("database is locked")

            res = expire_public_testimonies(
                pub_dir,
                arch_dir,
                days=30,
                today=date(2026, 1, 15),
                logger=logger,
                db=BrokenDB(),  # type: ignore[arg-type]
            )

            self.assertEqual(res.deleted_files, ())
            self.assertEqual(len(res.errors), 1)
            self.assertEqual(res.errors[0][0], public)
            self.assertTrue(public.is_file())

    def test_load_settings_validates_namer_keys(self) -> None:
        logger = make_test_logger("test_namer_settings")
        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.json"
            settings_path.write_text(
                """{
                    "namer_source_dir": "/tmp/sd",
                    "namer_filename_regex": "[invalid(",
                    "namer_testimony_max_seconds": -5,
                    "namer_testimony_public_days": 45,
                    "namer_hour_tolerance_min": "not-an-int",
                    "namer_min_keep_seconds": -1,
                    "namer_close_on_source_disconnect": false,
                    "namer_hour_slots": [{"hour": 0, "start": "bad", "end": "10:00"}],
                    "namer_autoopen_on_drive_insert": true,
                    "background_index_enabled": false,
                    "background_index_interval_seconds": 1
                }""",
                encoding="utf-8",
            )
            loaded = load_settings(settings_path, logger)
            self.assertEqual(loaded["namer_source_dir"], "/tmp/sd")
            self.assertIn("(?P<date>", str(loaded["namer_filename_regex"]))
            self.assertEqual(loaded["namer_testimony_max_seconds"], 1)
            self.assertEqual(loaded["namer_testimony_public_days"], 45)
            self.assertEqual(loaded["namer_hour_tolerance_min"], 20)
            self.assertEqual(len(loaded["namer_hour_slots"]), 7)  # type: ignore[arg-type]
            self.assertTrue(loaded["namer_autoopen_on_drive_insert"])
            self.assertEqual(loaded["namer_min_keep_seconds"], 0)
            self.assertFalse(loaded["namer_close_on_source_disconnect"])
            self.assertFalse(loaded["background_index_enabled"])
            self.assertEqual(loaded["background_index_interval_seconds"], 5)

    def test_setup_logger_skips_console_when_stderr_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch("sys.stderr", None):
                logger = setup_logger(Path(td) / "app.log")
            try:
                self.assertFalse(
                    any(type(handler) is logging.StreamHandler for handler in logger.handlers)
                )
                self.assertTrue(
                    any(
                        isinstance(handler, logging.FileHandler)
                        for handler in logger.handlers
                    )
                )
            finally:
                for handler in list(logger.handlers):
                    handler.close()
                    logger.removeHandler(handler)
