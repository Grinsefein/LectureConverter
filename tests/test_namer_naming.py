"""Unit tests for Auto Namer filename parsing, CamelCase, naming builders, and protected parts."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import unittest

from chapelsound.config import DEFAULT_NAMER_FILENAME_REGEX
from chapelsound.namer.models import PlannedFile
from chapelsound.namer.naming import (
    MONTH_ABBR,
    UNKNOWN_SERIES,
    build_lecture_rel_path,
    build_sunday_rel_path,
    build_testimony_filename,
    enforce_protected_name_parts,
    format_month_day,
    format_series_names,
    parse_recording_filename,
    sanitize_optional_segment,
    to_camel_case,
    week_number,
)


def _dummy_row(
    *,
    old_name: str = "REC20260102_093000.wav",
    recorded_at: datetime = datetime(2026, 1, 2, 9, 30, 0),
    rec_type: str = "L",
    series: str = "Importance of a Healthy Spirit",
    cross_week: bool = False,
    hour: int = 1,
    series_index: int = 4,
    generated_rel_path: str = "w01 Importance of a Healthy Spirit\\Jan02_hour1_ImportanceOfAHealthySpirit_04.wav",
) -> PlannedFile:
    return PlannedFile(
        source_path=Path(old_name),
        old_name=old_name,
        source_key=f"{old_name}|100|1000",
        size=100,
        mtime_ns=1000,
        duration_seconds=2400.0,
        recorded_at=recorded_at,
        filename_matched=True,
        date_from_mtime=False,
        rec_type=rec_type,  # type: ignore[arg-type]
        series=series,
        cross_week=cross_week,
        hour=hour,
        hour_uncertain=False,
        series_index=series_index,
        description="",
        testimony_name="Unknown",
        archive_immediately=False,
        delete_unused=False,
        generated_rel_path=generated_rel_path,
        edited_rel_path=generated_rel_path,
    )


class TestNamerNaming(unittest.TestCase):
    def test_parse_recording_filename_valid_separators_and_fallback(self) -> None:
        fallback_ts = datetime(2026, 5, 10, 14, 22, 0).timestamp()

        parsed_underscore = parse_recording_filename(
            "REC20260102_093015.wav", DEFAULT_NAMER_FILENAME_REGEX, fallback_ts
        )
        self.assertTrue(parsed_underscore.matched)
        self.assertFalse(parsed_underscore.date_from_mtime)
        self.assertEqual(parsed_underscore.recorded_at, datetime(2026, 1, 2, 9, 30, 15))

        parsed_dash = parse_recording_filename(
            "rec20260717-101500.WAV", DEFAULT_NAMER_FILENAME_REGEX, fallback_ts
        )
        self.assertTrue(parsed_dash.matched)
        self.assertEqual(parsed_dash.recorded_at, datetime(2026, 7, 17, 10, 15, 0))

        parsed_no_sep = parse_recording_filename(
            "REC20261118093000.wav", DEFAULT_NAMER_FILENAME_REGEX, fallback_ts
        )
        self.assertTrue(parsed_no_sep.matched)
        self.assertEqual(parsed_no_sep.recorded_at, datetime(2026, 11, 18, 9, 30, 0))

        parsed_invalid = parse_recording_filename(
            "VoiceNote_01.wav", DEFAULT_NAMER_FILENAME_REGEX, fallback_ts
        )
        self.assertFalse(parsed_invalid.matched)
        self.assertTrue(parsed_invalid.date_from_mtime)
        self.assertEqual(parsed_invalid.recorded_at, datetime.fromtimestamp(fallback_ts))

        # Invalid calendar date (Feb 30) falls back to mtime
        parsed_bad_date = parse_recording_filename(
            "REC20260230_093000.wav", DEFAULT_NAMER_FILENAME_REGEX, fallback_ts
        )
        self.assertFalse(parsed_bad_date.matched)
        self.assertTrue(parsed_bad_date.date_from_mtime)

    def test_fixed_english_months_and_iso_week_number(self) -> None:
        self.assertEqual(len(MONTH_ABBR), 13)
        self.assertEqual(MONTH_ABBR[1], "Jan")
        self.assertEqual(MONTH_ABBR[5], "May")
        self.assertEqual(MONTH_ABBR[12], "Dec")
        self.assertEqual(format_month_day(date(2026, 1, 2)), "Jan02")
        self.assertEqual(format_month_day(date(2026, 7, 17)), "Jul17")

        # Monday-start ISO week: 2026-01-02 is Friday of ISO week 1; 2026-01-04 is Sunday of ISO week 1; 2026-01-05 is Monday of ISO week 2
        self.assertEqual(week_number(date(2026, 1, 2)), 1)
        self.assertEqual(week_number(date(2026, 1, 4)), 1)
        self.assertEqual(week_number(date(2026, 1, 5)), 2)

    def test_to_camel_case_and_format_series_names(self) -> None:
        self.assertEqual(
            to_camel_case("Importance of a Healthy Spirit"),
            "ImportanceOfAHealthySpirit",
        )
        self.assertEqual(to_camel_case("Q&A"), "QA")
        self.assertEqual(to_camel_case("!SundayServices"), "SundayServices")
        self.assertEqual(
            to_camel_case("Souls and their Importance Lol"),
            "SoulsAndTheirImportanceLol",
        )

        folder, file_s = format_series_names("Importance of a Healthy Spirit")
        self.assertEqual(folder, "Importance of a Healthy Spirit")
        self.assertEqual(file_s, "ImportanceOfAHealthySpirit")

        folder_no_space, file_no_space = format_series_names("!Boldness:Part1")
        self.assertEqual(folder_no_space, "!Boldness_Part1")
        self.assertEqual(file_no_space, "Boldness_Part1")

        folder_qa, file_qa = format_series_names("Q&A")
        self.assertEqual(folder_qa, "Q&A")
        self.assertEqual(file_qa, "Q&A")

        self.assertEqual(format_series_names("   "), ("UnknownSeries", "UnknownSeries"))

    def test_build_lecture_rel_path_section_4_1_examples_and_cross_week(self) -> None:
        ex1 = build_lecture_rel_path(
            datetime(2026, 1, 2, 9, 30),
            "Importance of a Healthy Spirit",
            hour=1,
            series_index=4,
            description="ImportanceOfTheMind",
            sep="\\",
        )
        self.assertEqual(
            ex1,
            "w01 Importance of a Healthy Spirit\\Jan02_hour1_ImportanceOfAHealthySpirit_04_ImportanceOfTheMind.wav",
        )

        ex2 = build_lecture_rel_path(
            datetime(2026, 1, 2, 10, 35),
            "Importance of a Healthy Spirit",
            hour=2,
            series_index=5,
            description="ImportanceOfTheBody",
            sep="\\",
        )
        self.assertEqual(
            ex2,
            "w01 Importance of a Healthy Spirit\\Jan02_hour2_ImportanceOfAHealthySpirit_05_ImportanceOfTheBody.wav",
        )

        ex3 = build_lecture_rel_path(
            datetime(2026, 1, 2, 11, 30),
            "Importance of a Healthy Spirit",
            hour=3,
            series_index=6,
            description="SoulsAndTheirImportanceLol",
            sep="\\",
        )
        self.assertEqual(
            ex3,
            "w01 Importance of a Healthy Spirit\\Jan02_hour3_ImportanceOfAHealthySpirit_06_SoulsAndTheirImportanceLol.wav",
        )

        # 2026-06-26 is ISO week 26; let's also verify exact Jul17 example formatting
        ex4 = build_lecture_rel_path(
            datetime(2026, 6, 26, 9, 30),
            "Boldness",
            hour=1,
            series_index=3,
            description="",
            sep="\\",
        )
        self.assertEqual(ex4, "w26 Boldness\\Jun26_hour1_Boldness_03.wav")
        self.assertFalse(ex4.endswith("_.wav"))

        # Cross-week folder uses !Series without double !! and strips ! from filename
        cross = build_lecture_rel_path(
            datetime(2026, 6, 26, 9, 30),
            "!Boldness Series",
            hour=1,
            series_index=7,
            cross_week=True,
            sep="\\",
        )
        self.assertEqual(cross, "!Boldness Series\\Jun26_hour1_BoldnessSeries_07.wav")

    def test_build_sunday_rel_path_and_testimony_filename(self) -> None:
        s_no_desc = build_sunday_rel_path(datetime(2026, 1, 4, 10, 0), sep="\\")
        self.assertEqual(s_no_desc, "!SundayServices\\Jan04_SundayServices.wav")
        self.assertNotIn("__", s_no_desc)
        self.assertNotIn("!", s_no_desc.split("\\", 1)[1])

        s_with_desc = build_sunday_rel_path(
            datetime(2026, 1, 4, 10, 0), description="MorningMessage", sep="\\"
        )
        self.assertEqual(
            s_with_desc, "!SundayServices\\Jan04_SundayServices_MorningMessage.wav"
        )

        self.assertEqual(
            build_testimony_filename(datetime(2026, 1, 1, 9, 0), "John"),
            "Jan01_Testimony_John.wav",
        )
        self.assertEqual(
            build_testimony_filename(datetime(2026, 1, 1, 9, 0), "John", collision_index=2),
            "Jan01_Testimony_John_2.wav",
        )
        self.assertEqual(
            build_testimony_filename(datetime(2026, 1, 1, 9, 0), ""),
            "Jan01_Testimony_Unknown.wav",
        )

    def test_enforce_protected_name_parts(self) -> None:
        row = _dummy_row(
            generated_rel_path="w01 Boldness\\Jan02_hour1_Boldness_04.wav",
            series="Boldness",
            hour=1,
        )

        # Valid edit to series and description is preserved
        ok_path, reverted, msg = enforce_protected_name_parts(
            "w01 CustomSeries\\Jan02_hour1_CustomSeries_04_Notes.wav", row, sep="\\"
        )
        self.assertFalse(reverted)
        self.assertEqual(msg, "")
        self.assertEqual(
            ok_path, "w01 CustomSeries\\Jan02_hour1_CustomSeries_04_Notes.wav"
        )

        # Editing week, date, and hour reverts only protected tokens
        fixed, reverted, msg = enforce_protected_name_parts(
            "w99 CustomSeries\\Feb15_hour9_CustomSeries_04_Notes.wav", row, sep="\\"
        )
        self.assertTrue(reverted)
        self.assertIn("week", msg)
        self.assertIn("date", msg)
        self.assertIn("hour", msg)
        self.assertEqual(
            fixed, "w01 CustomSeries\\Jan02_hour1_CustomSeries_04_Notes.wav"
        )

        # Cross-week rows allow removing '!' freely
        cross_row = _dummy_row(
            cross_week=True,
            generated_rel_path="!Boldness\\Jan02_hour1_Boldness_04.wav",
        )
        cross_edited, cross_rev, _ = enforce_protected_name_parts(
            "Boldness\\Jan02_hour1_Boldness_04.wav", cross_row, sep="\\"
        )
        self.assertFalse(cross_rev)
        self.assertEqual(cross_edited, "Boldness\\Jan02_hour1_Boldness_04.wav")

        # Testimony protects MmmDD
        t_row = _dummy_row(
            rec_type="T",
            generated_rel_path="Jan02_Testimony_John.wav",
        )
        t_fixed, t_rev, _ = enforce_protected_name_parts(
            "Dec31_Testimony_Jane.wav", t_row, sep="\\"
        )
        self.assertTrue(t_rev)
        self.assertEqual(t_fixed, "Jan02_Testimony_Jane.wav")

        # D row always reverts to old_name
        d_row = _dummy_row(rec_type="D", old_name="REC20260102_093000.wav")
        d_fixed, d_rev, _ = enforce_protected_name_parts("anything.wav", d_row, sep="\\")
        self.assertTrue(d_rev)
        self.assertEqual(d_fixed, "REC20260102_093000.wav")

    def test_sanitize_optional_segment_edge_cases(self) -> None:
        self.assertEqual(sanitize_optional_segment("  ...Hello...  "), "Hello")
        self.assertEqual(
            sanitize_optional_segment('a/b\\c:d*e?f"g<h>i|j'),
            "a_b_c_d_e_f_g_h_i_j",
        )
        self.assertEqual(sanitize_optional_segment("   "), "")
        self.assertEqual(sanitize_optional_segment("..."), "")

    def test_format_series_names_edge_cases(self) -> None:
        self.assertEqual(
            format_series_names("  Importance of a Healthy Spirit  "),
            ("Importance of a Healthy Spirit", "ImportanceOfAHealthySpirit"),
        )
        self.assertEqual(format_series_names("Boldness!"), ("Boldness!", "Boldness"))
        self.assertEqual(
            format_series_names("   "), (UNKNOWN_SERIES, UNKNOWN_SERIES)
        )

    def test_testimony_filename_collision_and_blank_name(self) -> None:
        when = datetime(2026, 1, 2, 9, 0)
        self.assertEqual(
            build_testimony_filename(when, "John", 2),
            "Jan02_Testimony_John_2.wav",
        )
        self.assertEqual(
            build_testimony_filename(when, "   ", 1),
            "Jan02_Testimony_Unknown.wav",
        )

    def test_lecture_and_sunday_paths_sanitize_descriptions(self) -> None:
        lecture = build_lecture_rel_path(
            datetime(2026, 1, 2, 9, 30),
            "Église Vivante",
            2,
            3,
            'Intro: Part/1? "Grace"',
            sep="\\",
        )
        self.assertTrue(
            lecture.startswith("w01 Église Vivante\\Jan02_hour2_ÉgliseVivante_03_Intro_")
        )
        for bad in '<>:"/|?*':
            self.assertNotIn(bad, lecture.replace("\\", ""))

        sunday = build_sunday_rel_path(
            datetime(2026, 1, 4, 10, 0), "Communion: Part/2?", sep="\\"
        )
        self.assertTrue(sunday.startswith("!SundayServices\\Jan04_SundayServices_Communion_"))
        for bad in '<>:"/|?*':
            self.assertNotIn(bad, sunday.replace("\\", ""))
