"""Tests for the ffmpeg loudnorm-based audio content checker."""

from __future__ import annotations

from pathlib import Path
import json
import tempfile
import threading
import unittest
from unittest import mock

from chapelsound.loudness import (
    LoudnessBatch,
    LoudnessReport,
    analyze_batch,
    analyze_loudness,
    parse_loudnorm_json,
)


def _json_block(i: str, tp: str = "-2.0", lra: str = "7.0") -> str:
    return (
        "some ffmpeg log output\n"
        + json.dumps(
            {
                "input_i": i,
                "input_tp": tp,
                "input_lra": lra,
                "input_thresh": "-26.0",
                "output_i": i,
            }
        )
        + "\n"
    )


class TestLoudness(unittest.TestCase):
    def test_parse_loudnorm_json(self) -> None:
        parsed = parse_loudnorm_json(_json_block("-16.3"))
        assert parsed is not None
        self.assertAlmostEqual(parsed["integrated_lufs"], -16.3)
        self.assertAlmostEqual(parsed["true_peak_dbtp"], -2.0)
        self.assertAlmostEqual(parsed["lra_lu"], 7.0)

    def test_parse_silence_is_none(self) -> None:
        parsed = parse_loudnorm_json(_json_block("-inf"))
        assert parsed is not None
        self.assertIsNone(parsed["integrated_lufs"])

    def test_analyze_flags_quiet_and_clipping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "a.wav"
            path.write_bytes(b"wav")
            with mock.patch(
                "chapelsound.loudness.run_ffmpeg_cancellable",
                return_value=(0, _json_block("-24.0", tp="0.5"), False),
            ):
                report = analyze_loudness(path, "ffmpeg")
            self.assertFalse(report.ok)
            self.assertTrue(any("Too quiet" in i for i in report.issues))
            self.assertTrue(any("may clip" in i for i in report.issues))

    def test_analyze_accepts_in_range_audio(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "a.wav"
            path.write_bytes(b"wav")
            with mock.patch(
                "chapelsound.loudness.run_ffmpeg_cancellable",
                return_value=(0, _json_block("-15.7"), False),
            ):
                report = analyze_loudness(path, "ffmpeg")
            self.assertTrue(report.ok, report.issues)

    def test_missing_file_reports_error(self) -> None:
        report = analyze_loudness(Path("/nonexistent/file.wav"))
        self.assertFalse(report.ok)
        self.assertIn("not found", report.error)

    def test_batch_spread_and_consistency(self) -> None:
        reports = (
            LoudnessReport(path=Path("a.wav"), integrated_lufs=-16.0),
            LoudnessReport(path=Path("b.wav"), integrated_lufs=-15.0),
        )
        batch = LoudnessBatch(reports=reports)
        self.assertAlmostEqual(batch.spread_lu or 0.0, 1.0)
        self.assertTrue(batch.consistent)

    def test_batch_outlier_breaks_consistency(self) -> None:
        reports = (
            LoudnessReport(path=Path("a.wav"), integrated_lufs=-16.0),
            LoudnessReport(
                path=Path("b.wav"),
                integrated_lufs=-28.0,
                issues=("Too quiet",),
            ),
        )
        batch = LoudnessBatch(reports=reports)
        self.assertFalse(batch.consistent)
        self.assertEqual(len(batch.outliers), 1)


if __name__ == "__main__":
    unittest.main()
