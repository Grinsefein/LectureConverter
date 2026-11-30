"""Tests for Mutagen ID3v2.3 metadata round-trip, batch updates, and DB checksum sync."""

from __future__ import annotations

from pathlib import Path
import queue
import tempfile
import threading
import unittest

from mutagen.id3 import ID3

from chapelsound.db import LectureIndexDB
from chapelsound.metadata import (
    apply_metadata_to_file_and_sync_db,
    format_chapters_text,
    parse_chapters_text,
    read_audio_metadata,
)
from chapelsound.models import AudioMetadata, ChapterMark, ConversionOptions
from chapelsound.scanner import scan_wav_files_into_index
from tests.conftest import (
    create_minimal_mp3,
    create_minimal_png,
    create_test_wav,
    make_test_logger,
)


class TestMetadata(unittest.TestCase):
    def test_full_id3v23_round_trip_and_checksum_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            wav = create_test_wav(src / "romans_01.wav")
            mp3 = create_minimal_mp3(src / "romans_01.mp3")
            cover = create_minimal_png(root / "cover.png")

            db = LectureIndexDB(
                root / "idx.sqlite", make_test_logger(), journal_mode="DELETE"
            )
            opts = ConversionOptions(source_path=src, output_path=None)

            # Seed converted record
            meta = AudioMetadata(
                title="Justification by Faith",
                speaker="Pastor John",
                co_speaker="Sister Mary",
                album="Romans Study",
                album_artist="Chapel Sound",
                datetime_str="2026-10-14 10:30:00",
                term="Fall Term 2026",
                mirror_term_to_group=True,
                lecture_hour="Hour 2",
                track_number="1/12",
                disc_number="1/1",
                genre="Lecture",
                publisher="Chapel Media",
                copyright_text="CC BY-NC",
                language="eng",
                comment="Recorded on XR16",
                cover_art_path=str(cover),
                podcast_mode=True,
                podcast_category="Religion & Spirituality",
                podcast_desc="Romans verse-by-verse",
                source_sha256="a" * 64,
                recording_year="2026",
                source_format="WAV",
                source_filesize="1048576",
                duration="1200",
                transcript="Paul, a servant of Christ Jesus.",
                synced_lyrics=[("Paul, a servant of Christ Jesus.", 1000)],
                chapters=[
                    ChapterMark(start_ms=0, title="Introduction"),
                    ChapterMark(start_ms=65000, title="Main Exposition"),
                ],
                custom_tags={"ROOM": "Main Chapel", "MIXER": "XR16"},
            )

            db.upsert_record(
                {
                    "wav_path": str(wav.resolve()),
                    "rel_key": "romans_01.wav",
                    "mp3_path": str(mp3.resolve()),
                    "wav_size": wav.stat().st_size,
                    "wav_mtime_ns": wav.stat().st_mtime_ns,
                    "wav_checksum": "",
                    "mp3_size": mp3.stat().st_size,
                    "mp3_checksum": "stale",
                    "encode_profile": opts.encode_profile,
                    "preset_name": "Lecture",
                    "status": "converted",
                    "file_state": "ok",
                }
            )

            new_size, new_sum = apply_metadata_to_file_and_sync_db(
                mp3, meta, db=db, set_id="set_romans"
            )
            self.assertGreater(new_size, 0)
            self.assertTrue(new_sum)

            # Verify ID3v2.3 header version on disk
            raw_id3 = ID3(str(mp3))
            self.assertEqual(raw_id3.version[:2], (2, 3))

            # Verify full round-trip read
            loaded = read_audio_metadata(mp3)
            self.assertEqual(loaded.title, "Justification by Faith")
            self.assertEqual(loaded.speaker, "Pastor John")
            self.assertEqual(loaded.co_speaker, "Sister Mary")
            self.assertEqual(loaded.album, "Romans Study")
            self.assertEqual(loaded.album_artist, "Chapel Sound")
            self.assertEqual(loaded.datetime_str, "2026-10-14 10:30:00")
            self.assertEqual(loaded.term, "Fall Term 2026")
            self.assertEqual(loaded.lecture_hour, "Hour 2")
            self.assertEqual(loaded.track_number, "1/12")
            self.assertEqual(loaded.disc_number, "1/1")
            self.assertEqual(loaded.genre, "Lecture")
            self.assertEqual(loaded.publisher, "Chapel Media")
            self.assertEqual(loaded.copyright_text, "CC BY-NC")
            self.assertEqual(loaded.language, "eng")
            self.assertEqual(loaded.comment, "Recorded on XR16")
            self.assertIn("image/png", loaded.cover_art_info)
            self.assertTrue(loaded.podcast_mode)
            self.assertEqual(loaded.podcast_category, "Religion & Spirituality")
            self.assertEqual(loaded.source_sha256, "a" * 64)
            self.assertEqual(loaded.recording_year, "2026")
            self.assertEqual(loaded.source_format, "WAV")
            self.assertEqual(loaded.source_filesize, "1048576")
            self.assertEqual(loaded.duration, "1200")
            self.assertEqual(loaded.transcript, "Paul, a servant of Christ Jesus.")
            self.assertEqual(loaded.synced_lyrics, [("Paul, a servant of Christ Jesus.", 1000)])
            self.assertEqual(len(loaded.chapters), 2)
            self.assertEqual(loaded.chapters[1].title, "Main Exposition")
            self.assertEqual(
                loaded.custom_tags, {"ROOM": "Main Chapel", "MIXER": "XR16"}
            )

            # Verify deep scan reports OK (NOT mp3_altered!)
            scan_wav_files_into_index(
                opts,
                db,
                make_test_logger(),
                queue.Queue(),
                threading.Event(),
                deep_verify=True,
            )
            rec = db.get_record(str(wav.resolve()))
            assert rec is not None
            self.assertEqual(rec["file_state"], "ok")
            self.assertEqual(rec["set_id"], "set_romans")
            self.assertIn("Fall Term 2026", str(rec["meta_summary"]))

    def test_batch_partial_update_preserves_untouched_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = create_minimal_mp3(Path(td) / "track1.mp3")
            initial = AudioMetadata(
                title="Unique Track Title",
                speaker="Speaker A",
                album="Old Album",
                track_number="3/10",
            )
            apply_metadata_to_file_and_sync_db(mp3, initial)

            batch_patch = AudioMetadata(
                album="New Series",
                term="Winter Term 2027",
                mirror_term_to_group=True,
            )
            apply_metadata_to_file_and_sync_db(
                mp3,
                batch_patch,
                fields_to_write={"album", "term", "mirror_term_to_group"},
            )
            after = read_audio_metadata(mp3)
            self.assertEqual(after.title, "Unique Track Title")
            self.assertEqual(after.speaker, "Speaker A")
            self.assertEqual(after.track_number, "3/10")
            self.assertEqual(after.album, "New Series")
            self.assertEqual(after.term, "Winter Term 2027")

    def test_chapters_text_parse_and_format(self) -> None:
        raw = "00:00 Intro\n01:05:30 Q&A Session\n05:10 Main Point"
        chapters = parse_chapters_text(raw)
        self.assertEqual([c.title for c in chapters], ["Intro", "Main Point", "Q&A Session"])
        formatted = format_chapters_text(chapters)
        self.assertIn("05:10 Main Point", formatted)
        self.assertIn("01:05:30 Q&A Session", formatted)


if __name__ == "__main__":
    unittest.main()
