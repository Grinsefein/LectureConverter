"""Tests for filename formatting, deduplication, common_source_root, and cloud detection."""

from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from chapelsound.config import (
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    MACOS_SF_DATALESS,
)
from chapelsound.fs_utils import (
    build_output_destinations,
    common_source_root,
    eject_path,
    format_output_stem,
    is_cloud_only_stat,
    sanitize_filename,
)
from chapelsound.models import ConversionOptions


class TestNamingAndFs(unittest.TestCase):
    def test_sanitize_filename_removes_illegal_chars(self) -> None:
        self.assertEqual(sanitize_filename('a<b>c:d/e\\f|g?h*i.'), "a_b_c_d_e_f_g_h_i")
        self.assertEqual(sanitize_filename("   ...  "), "audio")

    def test_format_output_stem_patterns(self) -> None:
        wav = Path("/tmp/Sunday_Sermon.wav")
        self.assertEqual(
            format_output_stem(wav, "Lecture # - {name}", 0, 1, 2, 3),
            "Lecture 001 - Sunday_Sermon",
        )
        self.assertEqual(
            format_output_stem(wav, "{name}_{ext}_#", 2, 10, 5, 2),
            "Sunday_Sermon_wav_20",
        )
        self.assertEqual(format_output_stem(wav, "", 0, 1, 1, 1), "Sunday_Sermon")

    def test_bug7_source_mode_deduplicates_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "out"
            a = root / "dirA" / "sermon.wav"
            b = root / "dirB" / "sermon.wav"
            c = root / "dirC" / "sermon.wav"
            opts = ConversionOptions(
                source_path=a.parent,
                output_path=out_dir,
                naming_mode="source",
                output_format="mp3",
            )
            dests = build_output_destinations([a, b, c], a.parent, out_dir, opts)
            self.assertEqual(
                [p.name for p in dests],
                ["sermon.mp3", "sermon (2).mp3", "sermon (3).mp3"],
            )

    def test_bug2_and_9_common_source_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p1 = root / "2026" / "jan" / "a.wav"
            p2 = root / "2026" / "feb" / "b.wav"
            p1.parent.mkdir(parents=True)
            p2.parent.mkdir(parents=True)
            p1.write_bytes(b"1")
            p2.write_bytes(b"2")
            self.assertEqual(common_source_root([p1, p2]), (root / "2026").resolve())
            self.assertIsNone(common_source_root([]))

    def test_cloud_only_stat_windows_and_macos(self) -> None:
        with mock.patch("chapelsound.fs_utils.os.name", "nt"):
            st_cloud = SimpleNamespace(st_file_attributes=FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)
            st_off = SimpleNamespace(st_file_attributes=FILE_ATTRIBUTE_OFFLINE)
            st_local = SimpleNamespace(st_file_attributes=0x20)
            self.assertTrue(is_cloud_only_stat(st_cloud))  # type: ignore[arg-type]
            self.assertTrue(is_cloud_only_stat(st_off))  # type: ignore[arg-type]
            self.assertFalse(is_cloud_only_stat(st_local))  # type: ignore[arg-type]

        with (
            mock.patch("chapelsound.fs_utils.os.name", "posix"),
            mock.patch("chapelsound.fs_utils.sys.platform", "darwin"),
        ):
            st_dl = SimpleNamespace(st_flags=MACOS_SF_DATALESS)
            st_ok = SimpleNamespace(st_flags=0)
            self.assertTrue(is_cloud_only_stat(st_dl))  # type: ignore[arg-type]
            self.assertFalse(is_cloud_only_stat(st_ok))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()

    def test_eject_path_rejects_missing_path(self) -> None:
        ok, message = eject_path(Path("/definitely/not/a/real/path"))
        self.assertFalse(ok)
        self.assertIn("does not exist", message)
