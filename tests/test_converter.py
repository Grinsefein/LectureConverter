"""Tests for conversion job runner: Bug #5, Bug #8, caching, cloud skip, cancellation."""

from __future__ import annotations

from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest import mock

from chapelsound.converter import run_conversion_job
from chapelsound.archive import ArchiveResult
from chapelsound.db import LectureIndexDB
from chapelsound.models import AudioMetadata, ConversionOptions
from chapelsound.metadata import read_audio_metadata
from tests.conftest import create_fake_ffmpeg, create_test_wav, make_test_logger


class TestConverter(unittest.TestCase):
    def test_bug5_temp_suffix_matches_target_format_and_embeds_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            out = root / "out"
            wav = create_test_wav(src / "sermon.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="success")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )

            seen_targets: list[Path] = []
            orig_build = __import__(
                "chapelsound.converter", fromlist=["build_ffmpeg_command"]
            ).build_ffmpeg_command

            def _spy_build(w: Path, t: Path, o: ConversionOptions) -> list[str]:
                seen_targets.append(t)
                return orig_build(w, t, o)

            opts = ConversionOptions(
                source_path=src,
                output_path=out,
                output_format="mp3",
                ffmpeg_exe=str(fake_ffmpeg),
                embed_metadata=True,
                metadata_template=AudioMetadata(
                    speaker="Pastor John",
                    album="Romans Series",
                    term="Fall Term 2026",
                    genre="Sermon",
                ),
                metadata_auto_track=True,
                metadata_title_from_filename=True,
            )

            with mock.patch("chapelsound.converter.build_ffmpeg_command", side_effect=_spy_build):
                stats = run_conversion_job(
                    opts,
                    db,
                    make_test_logger(),
                    queue.Queue(),
                    threading.Event(),
                    target_files=[wav],
                )

            self.assertEqual(stats["converted"], 1)
            self.assertEqual(len(seen_targets), 1)
            self.assertTrue(seen_targets[0].name.endswith(".tmp.mp3"))

            mp3_out = out / "sermon.mp3"
            self.assertTrue(mp3_out.is_file())
            meta = read_audio_metadata(mp3_out)
            self.assertEqual(meta.title, "sermon")
            self.assertEqual(meta.speaker, "Pastor John")
            self.assertEqual(meta.album, "Romans Series")
            self.assertEqual(meta.term, "Fall Term 2026")
            self.assertEqual(meta.track_number, "1/1")

            # Verify m4a temp suffix too (Bug #5)
            seen_targets.clear()
            opts_m4a = ConversionOptions(
                source_path=src,
                output_path=out,
                output_format="m4a",
                quality="128",
                ffmpeg_exe=str(fake_ffmpeg),
            )
            with mock.patch("chapelsound.converter.build_ffmpeg_command", side_effect=_spy_build):
                run_conversion_job(
                    opts_m4a,
                    db,
                    make_test_logger(),
                    queue.Queue(),
                    threading.Event(),
                    target_files=[wav],
                )
            self.assertTrue(seen_targets[0].name.endswith(".tmp.m4a"))

    def test_bug8_target_destinations_preserves_custom_numbered_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            out = root / "out"
            w1 = create_test_wav(src / "a.wav")
            w2 = create_test_wav(src / "b.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="success")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )

            opts = ConversionOptions(
                source_path=src,
                output_path=out,
                ffmpeg_exe=str(fake_ffmpeg),
                naming_mode="custom",
                naming_pattern="Lecture #",
                naming_start=1,
                naming_step=1,
                naming_digits=2,
            )
            # Full batch -> Lecture 01.mp3 and Lecture 02.mp3
            run_conversion_job(
                opts, db, make_test_logger(), queue.Queue(), threading.Event()
            )
            self.assertTrue((out / "Lecture 01.mp3").is_file())
            self.assertTrue((out / "Lecture 02.mp3").is_file())

            # Re-convert only w2 with force=True and target_destinations={w2: Lecture 02.mp3}
            opts_force = ConversionOptions(
                source_path=src,
                output_path=out,
                ffmpeg_exe=str(fake_ffmpeg),
                force=True,
                naming_mode="custom",
                naming_pattern="Lecture #",
                naming_start=1,
                naming_step=1,
                naming_digits=2,
            )
            stats = run_conversion_job(
                opts_force,
                db,
                make_test_logger(),
                queue.Queue(),
                threading.Event(),
                target_files=[w2],
                target_destinations={w2: out / "Lecture 02.mp3"},
            )
            self.assertEqual(stats["converted"], 1)
            rec2 = db.get_record(str(w2.resolve()))
            assert rec2 is not None
            self.assertEqual(Path(str(rec2["mp3_path"])).name, "Lecture 02.mp3")

    def test_cache_skip_vs_force_and_cloud_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            out = root / "out"
            wav = create_test_wav(src / "c.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="success")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )

            opts = ConversionOptions(
                source_path=src, output_path=out, ffmpeg_exe=str(fake_ffmpeg)
            )
            s1 = run_conversion_job(
                opts, db, make_test_logger(), queue.Queue(), threading.Event()
            )
            self.assertEqual(s1["converted"], 1)

            s2 = run_conversion_job(
                opts, db, make_test_logger(), queue.Queue(), threading.Event()
            )
            self.assertEqual(s2["skipped"], 1)

            opts_force = ConversionOptions(
                source_path=src,
                output_path=out,
                ffmpeg_exe=str(fake_ffmpeg),
                force=True,
            )
            s3 = run_conversion_job(
                opts_force, db, make_test_logger(), queue.Queue(), threading.Event()
            )
            self.assertEqual(s3["converted"], 1)

            # Cloud-only WAV skipped when allow_cloud_download=False
            with mock.patch("chapelsound.converter.is_cloud_only_stat", return_value=True):
                s4 = run_conversion_job(
                    opts_force,
                    db,
                    make_test_logger(),
                    queue.Queue(),
                    threading.Event(),
                )
            self.assertEqual(s4["cloud_skipped"], 1)

    def test_verified_archive_rekeys_db_to_flac_and_removes_wav(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            wav = create_test_wav(src / "sermon.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="success")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(
                source_path=src,
                output_path=None,
                ffmpeg_exe=str(fake_ffmpeg),
                keep_flac=True,
                delete_wav_after_verify=True,
            )

            def fake_archive(source_path, lossy_path, flac_path, options, **_kwargs):
                flac_path.write_bytes(b"verified-flac-bytes")
                source_path.unlink()
                return ArchiveResult(
                    requested=True,
                    ok=True,
                    state="ok",
                    flac_path=flac_path,
                    flac_size=flac_path.stat().st_size,
                    flac_checksum="flacsum",
                    lossless_verified=True,
                    lossy_verified=True,
                    source_deleted=True,
                )

            with mock.patch(
                "chapelsound.converter.run_archive", side_effect=fake_archive
            ):
                stats = run_conversion_job(
                    opts,
                    db,
                    make_test_logger(),
                    queue.Queue(),
                    threading.Event(),
                    target_files=[wav],
                )

            self.assertEqual(stats["converted"], 1)
            flac = src / "sermon.flac"
            self.assertFalse(wav.exists())
            self.assertTrue(flac.is_file())
            self.assertIsNone(db.get_record(str(wav.resolve())))
            rec = db.get_record(str(flac.resolve()))
            assert rec is not None
            self.assertEqual(rec["source_kind"], "flac")
            self.assertEqual(rec["flac_checksum"], "flacsum")
            self.assertTrue(str(rec["mp3_path"]).endswith("sermon.mp3"))

    def test_failed_archive_keeps_wav_and_reports_verify_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            wav = create_test_wav(src / "kept.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="success")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(
                source_path=src,
                output_path=None,
                ffmpeg_exe=str(fake_ffmpeg),
            )
            with mock.patch(
                "chapelsound.converter.run_archive",
                return_value=ArchiveResult(
                    requested=True,
                    ok=False,
                    state="lossless_failed",
                    reason="PCM mismatch",
                ),
            ):
                stats = run_conversion_job(
                    opts,
                    db,
                    make_test_logger(),
                    queue.Queue(),
                    threading.Event(),
                    target_files=[wav],
                )
            self.assertEqual(stats["converted"], 1)
            self.assertTrue(wav.exists())
            rec = db.get_record(str(wav.resolve()))
            assert rec is not None
            self.assertEqual(rec["archive_state"], "lossless_failed")
            self.assertIn("FLAC archive failed", str(rec["notes"]))

    def test_custom_naming_never_deletes_source_wav(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            wav = create_test_wav(src / "sermon.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="success")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(
                source_path=src,
                output_path=None,
                ffmpeg_exe=str(fake_ffmpeg),
                naming_mode="custom",
                naming_pattern="Lecture #",
                naming_digits=2,
                keep_flac=True,
                delete_wav_after_verify=True,
            )
            delete_flags: list[bool] = []

            def fake_archive(source_path, lossy_path, flac_path, options, **kwargs):
                delete_flags.append(bool(kwargs.get("delete_source")))
                flac_path.write_bytes(b"verified-flac-bytes")
                return ArchiveResult(
                    requested=True,
                    ok=True,
                    state="source_kept",
                    flac_path=flac_path,
                    flac_size=flac_path.stat().st_size,
                    flac_checksum="flacsum",
                    lossless_verified=True,
                    lossy_verified=True,
                    source_deleted=False,
                )

            with mock.patch(
                "chapelsound.converter.run_archive", side_effect=fake_archive
            ):
                stats = run_conversion_job(
                    opts,
                    db,
                    make_test_logger(),
                    queue.Queue(),
                    threading.Event(),
                    target_files=[wav],
                )

            self.assertEqual(stats["converted"], 1)
            self.assertEqual(delete_flags, [False])
            self.assertTrue(wav.is_file())
            # The WAV remains the indexed source because it was not removed.
            rec = db.get_record(str(wav.resolve()))
            assert rec is not None
            self.assertEqual(rec["source_kind"], "wav")
            self.assertEqual(rec["archive_state"], "source_kept")

    def test_mid_encode_cancellation_cleans_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            out = root / "out"
            create_test_wav(src / "slow.wav")
            fake_ffmpeg = create_fake_ffmpeg(root / "bin", mode="sleep")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(
                source_path=src, output_path=out, ffmpeg_exe=str(fake_ffmpeg)
            )
            cancel = threading.Event()
            timer = threading.Timer(0.35, cancel.set)
            timer.start()
            try:
                run_conversion_job(opts, db, make_test_logger(), queue.Queue(), cancel)
            finally:
                timer.cancel()

            self.assertFalse((out / "slow.mp3").exists())
            tmp_files = list(out.glob("*.tmp*")) if out.exists() else []
            self.assertEqual(tmp_files, [])


if __name__ == "__main__":
    unittest.main()
