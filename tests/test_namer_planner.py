"""Unit tests for Auto Namer planning, classification, hour/series resolution, and tables."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from chapelsound.db import LectureIndexDB
from chapelsound.models import NamerSeries
from chapelsound.namer.models import NamerConfig, ParsedFilename
from chapelsound.autotag import metadata_from_planned_file
from chapelsound.namer.planner import (
    ExistingRecordingsIndex,
    apply_edited_lecture_name,
    classify_recording,
    determine_hour,
    determine_series,
    determine_series_index,
    find_duplicate_targets,
    make_source_key_from_stat,
    plan_batch,
    regenerate_batch_paths,
)
from chapelsound.namer.tables import (
    TestimonyMatcher,
    get_time_period,
    load_series_table,
    load_testimony_table,
)
from tests.conftest import make_test_logger


class TestNamerPlanner(unittest.TestCase):
    def test_classify_recording_order(self) -> None:
        matched_mon = ParsedFilename(True, datetime(2026, 1, 5, 9, 30), False)
        matched_sun = ParsedFilename(True, datetime(2026, 1, 4, 10, 0), False)
        unmatched = ParsedFilename(False, datetime(2026, 1, 5, 9, 30), True)

        self.assertEqual(classify_recording(unmatched, 2400.0, False, 900), "D")
        self.assertEqual(classify_recording(matched_mon, 2400.0, True, 900), "D")
        # Short duration -> Testimony even on Sunday
        self.assertEqual(classify_recording(matched_sun, 899.0, False, 900), "T")
        # >= 900s on Sunday -> Sunday Service
        self.assertEqual(classify_recording(matched_sun, 900.0, False, 900), "S")
        # >= 900s on Monday -> Lecture
        self.assertEqual(classify_recording(matched_mon, 2400.0, False, 900), "L")

    def test_determine_hour_normal_evening_6_7_conflict_and_uncertain(self) -> None:
        cfg = NamerConfig()
        slots = cfg.hour_slots

        # Normal morning / afternoon progression
        used: set[int] = set()
        h1, u1 = determine_hour(datetime(2026, 1, 2, 9, 32), slots, 20, used)
        self.assertEqual((h1, u1), (1, False))
        used.add(h1)

        h2, u2 = determine_hour(datetime(2026, 1, 2, 10, 34), slots, 20, used)
        self.assertEqual((h2, u2), (2, False))
        used.add(h2)

        h3, u3 = determine_hour(datetime(2026, 1, 2, 11, 35), slots, 20, used)
        self.assertEqual((h3, u3), (3, False))
        used.add(h3)

        h4, u4 = determine_hour(datetime(2026, 1, 2, 15, 0), slots, 20, used)
        self.assertEqual((h4, u4), (4, False))
        used.add(h4)

        h5, u5 = determine_hour(datetime(2026, 1, 2, 15, 55), slots, 20, used)
        self.assertEqual((h5, u5), (5, False))
        used.add(h5)

        # Evening lectures when afternoon 4 and 5 already occurred -> alt_hour 6 and 7
        h6, u6 = determine_hour(datetime(2026, 1, 2, 19, 15), slots, 20, used)
        self.assertEqual((h6, u6), (6, False))
        used.add(h6)

        h7, u7 = determine_hour(datetime(2026, 1, 2, 20, 10), slots, 20, used)
        self.assertEqual((h7, u7), (7, False))

        # Evening lectures WITHOUT afternoon 4 and 5 -> hours 4 and 5
        used_no_aft = {1, 2, 3}
        he4, ue4 = determine_hour(datetime(2026, 1, 3, 19, 15), slots, 20, used_no_aft)
        self.assertEqual((he4, ue4), (4, False))

        # Conflicting same slot on same day -> next free monotonic hour
        hc, uc = determine_hour(datetime(2026, 1, 3, 9, 31), slots, 20, {1})
        self.assertEqual((hc, uc), (2, False))

        # Out-of-tolerance time -> hour_uncertain=True and max_used + 1
        hu, uu = determine_hour(datetime(2026, 1, 3, 13, 30), slots, 20, {1, 2})
        self.assertEqual((hu, uu), (3, True))

    def test_determine_series_and_series_index(self) -> None:
        idx = ExistingRecordingsIndex(
            week_series={1: ["Existing Series"], 2: ["Series A", "Series B"]},
            max_index_by_folder={"w01 Existing Series": 3},
            max_index_by_series_key={"existingseries": 5},
        )
        table = {2: "Table Series Two", 3: "Table Series Three"}

        # Week 1: single existing folder wins
        self.assertEqual(determine_series(datetime(2026, 1, 2, 9, 30), idx, table), "Existing Series")
        # Week 2: multiple existing folders -> falls through to table
        self.assertEqual(determine_series(datetime(2026, 1, 6, 9, 30), idx, table), "Table Series Two")
        # Week 4: neither -> UnknownSeries
        self.assertEqual(determine_series(datetime(2026, 1, 20, 9, 30), idx, table), "UnknownSeries")

        batch_counts: dict[str, int] = {}
        n1, _ = determine_series_index(
            datetime(2026, 1, 2, 9, 30), "Existing Series", False, idx, batch_counts
        )
        n2, _ = determine_series_index(
            datetime(2026, 1, 2, 10, 35), "Existing Series", False, idx, batch_counts
        )
        self.assertEqual((n1, n2), (4, 5))

        # Cross-week series uses max_index_by_series_key across folders
        nc1, _ = determine_series_index(
            datetime(2026, 1, 2, 9, 30), "Existing Series", True, idx, batch_counts
        )
        self.assertEqual(nc1, 6)

    def test_tables_bom_malformed_and_testimony_matching(self) -> None:
        logger = make_test_logger("test_namer_tables")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            csv_path = root / "testimonies.csv"
            csv_path.write_bytes(
                b"\xef\xbb\xbf"
                b"2026-11-18,Morning,Joe\n"
                b"bad-line\n"
                b"2026-11-20,Morning,Josiah\n"
                b"2026-11-20,Morning,Jomama\n"
                b"2026-11-21,Evening,Josephine\n"
                b"2026-11-22,Afternoon,FallbackPerson\n"
            )
            entries = load_testimony_table(csv_path, logger=logger)
            self.assertEqual(len(entries), 5)

            matcher = TestimonyMatcher(entries)
            self.assertEqual(get_time_period(datetime(2026, 11, 20, 11, 59)), "Morning")
            self.assertEqual(get_time_period(datetime(2026, 11, 20, 12, 0)), "Afternoon")
            self.assertEqual(get_time_period(datetime(2026, 11, 20, 17, 0)), "Afternoon")
            self.assertEqual(get_time_period(datetime(2026, 11, 20, 17, 1)), "Evening")

            self.assertEqual(matcher.claim_name(datetime(2026, 11, 20, 9, 0)), "Josiah")
            self.assertEqual(matcher.claim_name(datetime(2026, 11, 20, 10, 0)), "Jomama")
            # Same date fallback when period doesn't match
            self.assertEqual(
                matcher.claim_name(datetime(2026, 11, 22, 9, 0)), "FallbackPerson"
            )
            # Exhausted / unknown date
            self.assertEqual(matcher.claim_name(datetime(2026, 11, 25, 9, 0)), "Unknown")

            txt_path = root / "series.txt"
            txt_path.write_text(
                "# Comment line\n\n11 Knowing The Way\nnot-a-week line\n12 Evenings of Time\n",
                encoding="utf-8",
            )
            series_map = load_series_table(txt_path, logger=logger)
            self.assertEqual(series_map, {11: "Knowing The Way", 12: "Evenings of Time"})

    def test_plan_batch_and_duplicate_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            pub_t = root / "testimonies"
            arch_t = root / "archive"
            src.mkdir()
            (rec / "w01 Boldness").mkdir(parents=True)
            (rec / "w01 Boldness" / "Jan01_hour1_Boldness_01.wav").write_bytes(b"x")
            (rec / "w01 Boldness" / "Jan01_hour2_Boldness_02.wav").write_bytes(b"x")

            f1 = src / "REC20260102_093000.wav"
            f2 = src / "REC20260102_103500.wav"
            f3 = src / "REC20260102_111500.wav"  # short testimony
            f4 = src / "REC20260104_100000.wav"  # Sunday
            f5 = src / "memo.wav"  # non-matching
            for f in (f1, f2, f3, f4, f5):
                f.write_bytes(b"wav")

            durations = {
                f1: 2500.0,
                f2: 2600.0,
                f3: 300.0,
                f4: 2400.0,
                f5: 2500.0,
            }
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=pub_t,
                testimony_archive_dir=arch_t,
                min_keep_seconds=0,
            )
            rows, avail_series, idx = plan_batch(
                cfg,
                duration_provider=lambda p: durations[p],
                sep="\\",
            )
            self.assertIn("Boldness", avail_series)
            by_name = {r.old_name: r for r in rows}

            self.assertEqual(by_name[f1.name].rec_type, "L")
            self.assertEqual(
                by_name[f1.name].generated_rel_path,
                "w01 Boldness\\Jan02_hour1_Boldness_03.wav",
            )
            self.assertEqual(by_name[f2.name].rec_type, "L")
            self.assertEqual(
                by_name[f2.name].generated_rel_path,
                "w01 Boldness\\Jan02_hour2_Boldness_04.wav",
            )
            self.assertEqual(by_name[f3.name].rec_type, "T")
            self.assertEqual(
                by_name[f3.name].generated_rel_path, "Jan02_Testimony_Unknown.wav"
            )
            self.assertEqual(by_name[f4.name].rec_type, "S")
            self.assertEqual(
                by_name[f4.name].generated_rel_path,
                "!SundayServices\\Jan04_SundayServices.wav",
            )
            self.assertEqual(by_name[f5.name].rec_type, "D")
            self.assertTrue(by_name[f5.name].date_from_mtime)

            # Test duplicate detection when user sets two rows to the same target
            self.assertEqual(find_duplicate_targets(rows, cfg), set())
            by_name[f2.name].edited_rel_path = by_name[f1.name].edited_rel_path
            dups = find_duplicate_targets(rows, cfg)
            self.assertEqual(len(dups), 2)

            # A row parked for manual editing is skipped, so its target does
            # not collide with the row that will actually be written.
            by_name[f2.name].needs_editing = True
            self.assertEqual(find_duplicate_targets(rows, cfg), set())
            by_name[f2.name].needs_editing = False

            # Regenerating cross-week updates path cleanly
            by_name[f1.name].cross_week = True
            regenerate_batch_paths(
                rows, by_name[f1.name], cfg, idx, recompute_indices_and_hours=True, sep="\\"
            )
            self.assertTrue(by_name[f1.name].generated_rel_path.startswith("!Boldness\\"))

    def test_multiple_series_in_week_requires_manual_choice(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            (rec / "w02 Series A").mkdir(parents=True)
            (rec / "w02 Series B").mkdir(parents=True)
            (rec / "w02 Series A" / "Jan06_hour1_SeriesA_01.wav").write_bytes(b"x")

            recording = src / "REC20260106_093000.wav"
            recording.write_bytes(b"wav")
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, available, _idx = plan_batch(
                cfg,
                duration_provider=lambda _p: 2500.0,
                sep="\\",
            )
            row = next(r for r in rows if r.old_name == recording.name)
            self.assertEqual(row.rec_type, "L")
            # No automatic disambiguation: fall back to the placeholder series.
            self.assertEqual(row.series, "UnknownSeries")
            self.assertIn("choose the series manually", row.status_note)
            self.assertIn("Series A", available)
            self.assertIn("Series B", available)

    def test_short_recordings_auto_marked_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            short = src / "REC20260105_093000.wav"
            short.write_bytes(b"x" * 500_000)
            long = src / "REC20260105_103000.wav"
            long.write_bytes(b"x" * 50)
            unknown = src / "REC20260105_113000.wav"
            unknown.write_bytes(b"x" * 50)
            durations = {
                short: 45.0,
                long: 2400.0,
                unknown: None,
            }

            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=60,
            )
            rows, _available, _idx = plan_batch(
                cfg, duration_provider=lambda p: durations[p]
            )
            by_name = {r.old_name: r for r in rows}

            # Duration, not size, decides: a large-but-short file is deleted and
            # a tiny-but-long file is kept.
            self.assertEqual(by_name[short.name].rec_type, "D")
            self.assertTrue(by_name[short.name].delete_unused)
            self.assertIn("Auto-marked DELETE", by_name[short.name].status_note)
            self.assertIn("60 s", by_name[short.name].status_note)
            self.assertEqual(by_name[long.name].rec_type, "L")
            self.assertFalse(by_name[long.name].delete_unused)
            # Unknown duration must never be guessed from the file size.
            self.assertNotEqual(by_name[unknown.name].rec_type, "D")

    def test_plan_batch_prefers_sqlite_series_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            (src / "REC20260105_093000.wav").write_bytes(b"wav")
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.upsert_namer_series(
                NamerSeries(series_id="w02", week_number=2, name="DB Series")
            )
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, available, _idx = plan_batch(
                cfg,
                duration_provider=lambda _p: 2400.0,
                db=db,
            )
            self.assertEqual(rows[0].series, "DB Series")
            self.assertIn("DB Series", available)

    def test_edited_lecture_number_renumbers_following_and_tags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            names = (
                "REC20260105_093000.wav",
                "REC20260105_103500.wav",
                "REC20260105_111500.wav",
            )
            for name in names:
                (src / name).write_bytes(b"wav")

            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, _available, _idx = plan_batch(
                cfg, duration_provider=lambda _p: 2400.0, sep="\\"
            )
            rows.sort(key=lambda r: r.recorded_at)
            self.assertEqual([r.series_index for r in rows], [1, 2, 3])

            first = rows[0]
            edited = first.generated_rel_path.replace("_01", "_05", 1)
            self.assertIn("_05", edited)
            changed = apply_edited_lecture_name(rows, first, edited, sep="\\")
            self.assertTrue(changed)

            self.assertEqual(first.series_index, 5)
            self.assertEqual([r.series_index for r in rows], [5, 6, 7])
            self.assertTrue(rows[1].generated_rel_path.endswith("_06.wav"))
            self.assertTrue(rows[2].generated_rel_path.endswith("_07.wav"))

            # Tags are built from the row, so the edited number reaches the file.
            meta = metadata_from_planned_file(first)
            self.assertEqual(meta.track_number, "05")

    def test_needs_editing_queue_is_loaded_from_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            src.mkdir()
            wav = src / "REC20260105_093000.wav"
            wav.write_bytes(b"wav")
            st = wav.stat()
            key = make_source_key_from_stat(wav.name, st.st_size, st.st_mtime_ns)
            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            db.upsert_namer_edit(key, str(wav), "join with the next part")
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=root / "rec",
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, _available, _idx = plan_batch(
                cfg,
                duration_provider=lambda _p: 2400.0,
                db=db,
            )
            self.assertTrue(rows[0].needs_editing)
            self.assertEqual(rows[0].edit_note, "join with the next part")
            self.assertIn("Marked for editing", rows[0].status_note)

    def test_edited_lecture_number_ignores_invalid_and_non_lecture_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            src.mkdir()
            (src / "REC20260105_093000.wav").write_bytes(b"wav")
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=root / "rec",
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, _available, _idx = plan_batch(
                cfg, duration_provider=lambda _p: 2400.0, sep="\\"
            )
            row = rows[0]
            original_index = row.series_index
            self.assertFalse(
                apply_edited_lecture_name(rows, row, "not-a-lecture.wav", sep="\\")
            )
            self.assertEqual(row.series_index, original_index)

            row.rec_type = "T"
            self.assertFalse(
                apply_edited_lecture_name(
                    rows, row, row.generated_rel_path.replace("_01", "_09"), sep="\\"
                )
            )

    def test_edited_lecture_number_does_not_cross_week_folders(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            src.mkdir()
            for name in ("REC20260105_093000.wav", "REC20260112_093000.wav"):
                (src / name).write_bytes(b"wav")
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=root / "rec",
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, _available, _idx = plan_batch(
                cfg, duration_provider=lambda _p: 2400.0, sep="\\"
            )
            rows.sort(key=lambda r: r.recorded_at)
            self.assertNotEqual(
                rows[0].generated_rel_path.rpartition("\\")[0],
                rows[1].generated_rel_path.rpartition("\\")[0],
            )
            first = rows[0]
            edited = first.generated_rel_path.replace("_01", "_05", 1)
            self.assertTrue(apply_edited_lecture_name(rows, first, edited, sep="\\"))
            self.assertEqual(first.series_index, 5)
            # A different week folder keeps its own numbering.
            self.assertEqual(rows[1].series_index, 1)

    def test_edited_description_updates_tags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            rec = root / "rec"
            src.mkdir()
            (src / "REC20260105_093000.wav").write_bytes(b"wav")
            cfg = NamerConfig(
                source_dir=src,
                recordings_dir=rec,
                testimony_dir=root / "public",
                testimony_archive_dir=root / "archive",
                min_keep_seconds=0,
            )
            rows, _available, _idx = plan_batch(
                cfg, duration_provider=lambda _p: 2400.0, sep="\\"
            )
            row = rows[0]
            edited = row.generated_rel_path.replace(".wav", "_GraceAndTruth.wav")
            self.assertTrue(
                apply_edited_lecture_name(rows, row, edited, sep="\\")
            )
            self.assertEqual(row.description, "GraceAndTruth")
            self.assertEqual(metadata_from_planned_file(row).title, "GraceAndTruth")
