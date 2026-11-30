"""Tests for lossless and lossy audio verification helpers."""

from __future__ import annotations

from array import array
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from chapelsound.models import ConversionOptions
import chapelsound.verify as verify


class TestVerify(unittest.TestCase):
    def _temp_pair(self, suffix_a: str = ".wav", suffix_b: str = ".flac") -> tuple[Path, Path]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        first = root / f"a{suffix_a}"
        second = root / f"a{suffix_b}"
        first.write_bytes(b"x")
        second.write_bytes(b"x")
        return first, second

    def test_envelope_correlation_detects_similar_and_different_signals(self) -> None:
        base = [0.1, 0.5, 0.2, 0.8, 0.3, 0.9, 0.4, 0.7]
        self.assertGreater(verify.envelope_correlation(base, base), 0.99)
        shifted = [0.0, 0.1, 0.5, 0.2, 0.8, 0.3, 0.9, 0.4]
        self.assertGreater(verify.envelope_correlation(base, shifted), 0.95)
        reversed_signal = list(reversed(base))
        self.assertLess(verify.envelope_correlation(base, reversed_signal), 0.95)

    def test_stream_pcm_stats_computes_levels_and_envelope(self) -> None:
        samples = array("h", [1000] * 2000 + [0] * 2000)
        if sys.byteorder == "big":
            samples.byteswap()
        raw = samples.tobytes()

        def fake_stream(*_args, **_kwargs):
            yield raw

        with mock.patch.object(verify, "_stream_stdout", fake_stream):
            stats = verify._stream_pcm_stats(
                Path("fake.wav"), "ffmpeg", "", None
            )
        self.assertAlmostEqual(stats.duration, 0.5, places=3)
        self.assertAlmostEqual(stats.peak, 1000 / 32768, places=4)
        self.assertAlmostEqual(stats.rms, math.sqrt(0.5) * 1000 / 32768, places=4)
        self.assertEqual(len(stats.envelope), 2)
        self.assertGreater(stats.envelope[0], stats.envelope[1])

    def test_verify_lossless_accepts_matching_pcm_and_rejects_mismatch(self) -> None:
        ref, cand = self._temp_pair()
        info = verify.AudioInfo(
            duration=1.0,
            sample_rate=16000,
            channels=1,
            sample_fmt="s16",
            codec="pcm_s16le",
        )
        with mock.patch.object(verify, "probe_audio_info", return_value=info):
            with mock.patch.object(
                verify,
                "_canonical_pcm_sha256",
                side_effect=[("abc", 100), ("abc", 100)],
            ):
                ok = verify.verify_lossless(ref, cand)
            self.assertTrue(ok.ok)

            with mock.patch.object(
                verify,
                "_canonical_pcm_sha256",
                side_effect=[("abc", 100), ("def", 100)],
            ):
                bad = verify.verify_lossless(ref, cand)
            self.assertFalse(bad.ok)
            self.assertIn("content mismatch", bad.reason)

    def test_verify_lossy_duration_and_envelope_rules(self) -> None:
        ref_path, cand_path = self._temp_pair(".wav", ".mp3")
        options = ConversionOptions(source_path=Path("."), output_path=None)
        ref_stats = verify.PcmStats(
            duration=10.0,
            rms=0.1,
            peak=0.5,
            envelope=(0.1, 0.2, 0.3, 0.2, 0.1),
        )
        near_stats = verify.PcmStats(
            duration=10.02,
            rms=0.105,
            peak=0.52,
            envelope=(0.1, 0.2, 0.3, 0.2, 0.1),
        )
        far_stats = verify.PcmStats(
            duration=20.0,
            rms=0.9,
            peak=1.0,
            envelope=(1.0, 0.0, 1.0, 0.0, 1.0),
        )
        info = verify.AudioInfo(10.0, 16000, 1, "s16", "mp3")
        with mock.patch.object(verify, "probe_audio_info", return_value=info):
            with mock.patch.object(
                verify, "build_audio_filter_chain", return_value=""
            ):
                with mock.patch.object(
                    verify,
                    "_stream_pcm_stats",
                    side_effect=[ref_stats, near_stats],
                ):
                    ok = verify.verify_lossy(
                        ref_path, cand_path, options
                    )
                self.assertTrue(ok.ok)

                with mock.patch.object(
                    verify,
                    "_stream_pcm_stats",
                    side_effect=[ref_stats, far_stats],
                ):
                    bad = verify.verify_lossy(
                        ref_path, cand_path, options
                    )
                self.assertFalse(bad.ok)
                self.assertIn("Duration", bad.reason)

    def test_verify_lossy_level_and_envelope_failures(self) -> None:
        ref_path, cand_path = self._temp_pair(".wav", ".mp3")
        options = ConversionOptions(source_path=Path("."), output_path=None)
        info = verify.AudioInfo(10.0, 16000, 1, "s16", "mp3")
        ref_stats = verify.PcmStats(
            duration=10.0, rms=0.1, peak=0.5, envelope=(0.1, 0.2, 0.3, 0.2, 0.1)
        )
        loud_stats = verify.PcmStats(
            duration=10.0, rms=0.5, peak=0.5, envelope=(0.1, 0.2, 0.3, 0.2, 0.1)
        )
        wrong_shape = verify.PcmStats(
            duration=10.0, rms=0.1, peak=0.5, envelope=(0.5, 0.0, 0.5, 0.0, 0.5)
        )
        with mock.patch.object(verify, "probe_audio_info", return_value=info):
            with mock.patch.object(verify, "build_audio_filter_chain", return_value=""):
                with mock.patch.object(
                    verify, "_stream_pcm_stats", side_effect=[ref_stats, loud_stats]
                ):
                    self.assertFalse(
                        verify.verify_lossy(ref_path, cand_path, options).ok
                    )
                with mock.patch.object(
                    verify, "_stream_pcm_stats", side_effect=[ref_stats, wrong_shape]
                ):
                    bad = verify.verify_lossy(
                        ref_path, cand_path, options
                    )
                    self.assertFalse(bad.ok)
                    self.assertIn("correlation", bad.reason)


if __name__ == "__main__":
    unittest.main()
