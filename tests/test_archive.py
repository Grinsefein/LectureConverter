"""Tests for the shared FLAC archive engine and source discovery."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from chapelsound.archive import run_archive
from chapelsound.fs_utils import find_source_files
from chapelsound.models import ConversionOptions
from chapelsound.verify import VerifyResult
from tests.conftest import create_test_wav, make_test_logger


class TestArchiveEngine(unittest.TestCase):
    def _options(self, **kwargs: object) -> ConversionOptions:
        return ConversionOptions(
            source_path=Path("."),
            output_path=None,
            ffmpeg_exe="ffmpeg",
            **kwargs,
        )

    def test_disabled_archive_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav = create_test_wav(root / "a.wav")
            mp3 = root / "a.mp3"
            mp3.write_bytes(b"mp3")
            result = run_archive(
                wav, mp3, root / "a.flac", self._options(keep_flac=False)
            )
            self.assertFalse(result.requested)
            self.assertTrue(wav.is_file())

    def test_verified_archive_replaces_source_and_deletes_wav(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav = create_test_wav(root / "a.wav")
            mp3 = root / "a.mp3"
            mp3.write_bytes(b"mp3")

            def fake_run(cmd, *_args, **_kwargs):
                Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
                Path(cmd[-1]).write_bytes(b"flac-bytes")
                return 0, "", False

            with mock.patch(
                "chapelsound.archive.run_ffmpeg_cancellable", side_effect=fake_run
            ), mock.patch(
                "chapelsound.archive.verify_lossless",
                return_value=VerifyResult(True),
            ), mock.patch(
                "chapelsound.archive.verify_lossy",
                return_value=VerifyResult(True),
            ):
                result = run_archive(
                    wav,
                    mp3,
                    root / "a.flac",
                    self._options(),
                    cancel_event=threading.Event(),
                    delete_source=True,
                )

            self.assertTrue(result.ok)
            self.assertTrue(result.lossless_verified)
            self.assertTrue(result.source_deleted)
            self.assertFalse(wav.exists())
            self.assertTrue((root / "a.flac").is_file())
            self.assertGreater(result.flac_size, 0)

    def test_lossless_failure_keeps_source_and_removes_temp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav = create_test_wav(root / "a.wav")
            mp3 = root / "a.mp3"
            mp3.write_bytes(b"mp3")

            def fake_run(cmd, *_args, **_kwargs):
                Path(cmd[-1]).write_bytes(b"bad-flac")
                return 0, "", False

            with mock.patch(
                "chapelsound.archive.run_ffmpeg_cancellable", side_effect=fake_run
            ), mock.patch(
                "chapelsound.archive.verify_lossless",
                return_value=VerifyResult(False, "PCM content mismatch"),
            ):
                result = run_archive(
                    wav,
                    mp3,
                    root / "a.flac",
                    self._options(),
                    cancel_event=threading.Event(),
                    delete_source=True,
                )

            self.assertFalse(result.ok)
            self.assertTrue(wav.is_file())
            self.assertFalse((root / "a.flac").exists())
            leftovers = list(root.glob("*.tmp*"))
            self.assertEqual(leftovers, [])

    def test_lossy_failure_keeps_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav = create_test_wav(root / "a.wav")
            mp3 = root / "a.mp3"
            mp3.write_bytes(b"mp3")

            def fake_run(cmd, *_args, **_kwargs):
                Path(cmd[-1]).write_bytes(b"flac-bytes")
                return 0, "", False

            with mock.patch(
                "chapelsound.archive.run_ffmpeg_cancellable", side_effect=fake_run
            ), mock.patch(
                "chapelsound.archive.verify_lossless",
                return_value=VerifyResult(True),
            ), mock.patch(
                "chapelsound.archive.verify_lossy",
                return_value=VerifyResult(False, "Duration differs"),
            ):
                result = run_archive(
                    wav,
                    mp3,
                    root / "a.flac",
                    self._options(),
                    cancel_event=threading.Event(),
                    delete_source=True,
                )

            self.assertFalse(result.ok)
            self.assertTrue(wav.is_file())
            self.assertFalse((root / "a.flac").exists())


class TestFindSourceFiles(unittest.TestCase):
    def test_flac_archive_next_to_wav_is_not_a_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            create_test_wav(root / "a.wav")
            (root / "a.flac").write_bytes(b"flac")
            (root / "b.flac").write_bytes(b"flac")
            files = find_source_files(root, make_test_logger())
            names = sorted(p.name for p in files)
            self.assertEqual(names, ["a.wav", "b.flac"])


if __name__ == "__main__":
    unittest.main()
