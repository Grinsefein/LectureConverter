"""Tests for low-RAM whisper.cpp transcription, cancellation, and USLT/SYLT embedding."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from chapelsound.db import LectureIndexDB
from chapelsound.metadata import read_audio_metadata
from chapelsound.models import TranscriptionOptions
from chapelsound.transcriber import transcribe_and_embed
from tests.conftest import (
    create_fake_whisper_cli,
    create_minimal_mp3,
    make_test_logger,
)


class TestTranscriber(unittest.TestCase):
    def test_whisper_cli_transcribe_and_embed_syncs_db(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mp3 = create_minimal_mp3(root / "sermon.mp3")
            fake_cli = create_fake_whisper_cli(root / "bin", mode="success")
            fake_model = root / "models" / "ggml-tiny.bin"
            fake_model.parent.mkdir(parents=True)
            fake_model.write_bytes(b"ggml")

            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.upsert_record(
                {
                    "wav_path": str((root / "sermon.wav").resolve()),
                    "rel_key": "sermon.wav",
                    "mp3_path": str(mp3.resolve()),
                    "status": "converted",
                    "file_state": "mp3_altered",
                    "mp3_size": 10,
                    "mp3_checksum": "stale",
                }
            )

            opts = TranscriptionOptions(
                enabled=True,
                backend="whisper_cpp",
                model_name="tiny",
                model_path=str(fake_model),
                whisper_cli_exe=str(fake_cli),
                embed_in_mp3=True,
                export_srt=True,
                export_txt=True,
            )

            def _fake_extract(audio_p: Path, target_wav: Path, **_kw: object) -> tuple[bool, str]:
                target_wav.write_bytes(b"RIFF0000WAVE")
                return True, ""

            with mock.patch(
                "chapelsound.transcriber.extract_pcm_wav_16k_mono",
                side_effect=_fake_extract,
            ):
                res = transcribe_and_embed(mp3, opts, db=db)

            self.assertIn("Grace and peace to you.", res.text)
            self.assertEqual(len(res.segments), 2)
            self.assertTrue(mp3.with_suffix(".srt").is_file())
            self.assertTrue(mp3.with_suffix(".txt").is_file())

            meta = read_audio_metadata(mp3)
            self.assertIn("Welcome to today's lecture.", meta.transcript)
            self.assertEqual(len(meta.synced_lyrics), 2)

            rec = db.get_record(str((root / "sermon.wav").resolve()))
            assert rec is not None
            self.assertEqual(rec["file_state"], "ok")
            self.assertEqual(rec["mp3_size"], mp3.stat().st_size)

    def test_whisper_cli_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mp3 = create_minimal_mp3(root / "slow.mp3")
            fake_cli = create_fake_whisper_cli(root / "bin", mode="sleep")
            fake_model = root / "ggml-tiny.bin"
            fake_model.write_bytes(b"ggml")

            opts = TranscriptionOptions(
                enabled=True,
                backend="whisper_cpp",
                model_name="tiny",
                model_path=str(fake_model),
                whisper_cli_exe=str(fake_cli),
            )

            def _fake_extract(audio_p: Path, target_wav: Path, **_kw: object) -> tuple[bool, str]:
                target_wav.write_bytes(b"RIFF0000WAVE")
                return True, ""

            cancel = threading.Event()
            timer = threading.Timer(0.3, cancel.set)
            timer.start()
            try:
                with mock.patch(
                    "chapelsound.transcriber.extract_pcm_wav_16k_mono",
                    side_effect=_fake_extract,
                ):
                    with self.assertRaises(RuntimeError):
                        transcribe_and_embed(mp3, opts, cancel_event=cancel)
            finally:
                timer.cancel()


if __name__ == "__main__":
    unittest.main()
