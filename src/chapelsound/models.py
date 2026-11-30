"""Core dataclasses for ChapelSound LectureConverter."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re


@dataclass(frozen=True)
class OutputFormat:
    format_id: str
    label: str
    extension: str
    encoder: str
    quality_label: str
    quality_choices: tuple[str, ...]
    default_quality: str
    description: str
    lossless: bool = False


@dataclass(frozen=True)
class AudioPreset:
    preset_id: str
    label: str
    quality: str
    channels: int  # 0 = keep source, 1 = mono, 2 = stereo
    sample_rate: str  # "source", "44100", "48000", "32000"
    audio_filter: str
    description: str


@dataclass
class ChapterMark:
    """Single chapter marker stored in ID3 CHAP/CTOC frames."""

    start_ms: int
    title: str
    end_ms: int | None = None


@dataclass
class AudioMetadata:
    """Rich metadata model for lectures, sermons, series, sets, and transcripts."""

    title: str = ""
    speaker: str = ""
    co_speaker: str = ""
    album: str = ""  # Lecture Series / Album (TALB)
    series: str = ""  # Content Group / Series Parent (TIT1)
    album_artist: str = ""  # TPE2
    datetime_str: str = ""  # TDRC / TYER+TDAT+TIME + TXXX:RECORDING_DATETIME
    term: str = ""  # TXXX:TERM (+ optional TIT1 mirror)
    mirror_term_to_group: bool = True
    lecture_hour: str = ""  # TXXX:LECTURE_HOUR + TIT3
    track_number: str = ""  # TRCK (e.g. "1/12")
    disc_number: str = ""  # TPOS (e.g. "1/1")
    genre: str = ""  # TCON
    publisher: str = ""  # TPUB
    copyright_text: str = ""  # TCOP
    language: str = ""  # TLAN (3-letter ISO code, e.g. eng, deu, swe)
    comment: str = ""  # COMM
    cover_art_path: str = ""  # APIC source path
    cover_art_info: str = ""  # Read-only description of embedded APIC
    podcast_mode: bool = False  # PCST/TDES/TGID/TCAT
    podcast_category: str = ""
    podcast_desc: str = ""
    source_sha256: str = ""  # TXXX:SOURCE_SHA256
    recording_year: str = ""
    source_format: str = ""
    source_filesize: str = ""
    duration: str = ""
    transcript: str = ""  # USLT
    synced_lyrics: list[tuple[str, int]] = field(default_factory=list)  # SYLT
    chapters: list[ChapterMark] = field(default_factory=list)  # CHAP/CTOC
    custom_tags: dict[str, str] = field(default_factory=dict)  # TXXX:<KEY>

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "speaker": self.speaker,
            "co_speaker": self.co_speaker,
            "album": self.album,
            "series": self.series,
            "album_artist": self.album_artist,
            "datetime_str": self.datetime_str,
            "term": self.term,
            "mirror_term_to_group": bool(self.mirror_term_to_group),
            "lecture_hour": self.lecture_hour,
            "track_number": self.track_number,
            "disc_number": self.disc_number,
            "genre": self.genre,
            "publisher": self.publisher,
            "copyright_text": self.copyright_text,
            "language": self.language,
            "comment": self.comment,
            "cover_art_path": self.cover_art_path,
            "podcast_mode": bool(self.podcast_mode),
            "podcast_category": self.podcast_category,
            "podcast_desc": self.podcast_desc,
            "source_sha256": self.source_sha256,
            "recording_year": self.recording_year,
            "source_format": self.source_format,
            "source_filesize": self.source_filesize,
            "duration": self.duration,
            "transcript": self.transcript,
            "chapters": [
                {"start_ms": c.start_ms, "end_ms": c.end_ms, "title": c.title}
                for c in self.chapters
            ],
            "custom_tags": dict(self.custom_tags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "AudioMetadata":
        if not isinstance(data, dict):
            return cls()
        raw_chapters = data.get("chapters")
        chapters: list[ChapterMark] = []
        if isinstance(raw_chapters, list):
            for ch in raw_chapters:
                if isinstance(ch, dict):
                    try:
                        start_ms = int(ch.get("start_ms") or 0)
                    except (TypeError, ValueError):
                        continue
                    end_raw = ch.get("end_ms")
                    end_ms = int(end_raw) if isinstance(end_raw, int) else None
                    title = str(ch.get("title") or "").strip()
                    if title:
                        chapters.append(
                            ChapterMark(start_ms=start_ms, end_ms=end_ms, title=title)
                        )
        raw_custom = data.get("custom_tags")
        custom_tags: dict[str, str] = {}
        if isinstance(raw_custom, dict):
            for k, v in raw_custom.items():
                key_str = str(k).strip()
                if key_str:
                    custom_tags[key_str] = str(v)
        return cls(
            title=str(data.get("title") or ""),
            speaker=str(data.get("speaker") or ""),
            album=str(data.get("album") or ""),
            series=str(data.get("series") or ""),
            album_artist=str(data.get("album_artist") or ""),
            datetime_str=str(data.get("datetime_str") or ""),
            term=str(data.get("term") or ""),
            mirror_term_to_group=bool(data.get("mirror_term_to_group", True)),
            lecture_hour=str(data.get("lecture_hour") or ""),
            track_number=str(data.get("track_number") or ""),
            disc_number=str(data.get("disc_number") or ""),
            genre=str(data.get("genre") or ""),
            publisher=str(data.get("publisher") or ""),
            copyright_text=str(data.get("copyright_text") or ""),
            language=str(data.get("language") or ""),
            comment=str(data.get("comment") or ""),
            cover_art_path=str(data.get("cover_art_path") or ""),
            podcast_mode=bool(data.get("podcast_mode", False)),
            podcast_category=str(data.get("podcast_category") or ""),
            podcast_desc=str(data.get("podcast_desc") or ""),
            source_sha256=str(data.get("source_sha256") or ""),
            transcript=str(data.get("transcript") or ""),
            chapters=chapters,
            custom_tags=custom_tags,
        )


@dataclass
class NamerSeries:
    """Week-to-series mapping persisted in SQLite and used by the Auto Namer."""

    series_id: str
    week_number: int
    name: str
    term: str = ""
    updated_at: str = ""


@dataclass
class AlbumSet:
    """Reusable Set / Album / Lecture Series definition persisted in SQLite."""

    set_id: str
    name: str
    series: str = ""
    term: str = ""
    mirror_term_to_group: bool = True
    album_artist: str = ""
    default_speaker: str = ""
    default_datetime: str = ""
    default_genre: str = "Lecture"
    publisher: str = ""
    language: str = ""
    cover_art_path: str = ""
    default_comment: str = ""
    podcast_mode: bool = False
    custom_tags: dict[str, str] = field(default_factory=dict)
    updated_at: str = ""

    def to_metadata(self) -> AudioMetadata:
        return AudioMetadata(
            speaker=self.default_speaker,
            album=self.name,
            series=self.series,
            album_artist=self.album_artist,
            datetime_str=self.default_datetime,
            term=self.term,
            mirror_term_to_group=self.mirror_term_to_group,
            genre=self.default_genre,
            publisher=self.publisher,
            language=self.language,
            cover_art_path=self.cover_art_path,
            comment=self.default_comment,
            podcast_mode=self.podcast_mode,
            custom_tags=dict(self.custom_tags),
        )


@dataclass(frozen=True)
class TranscriptionOptions:
    """Optional low-RAM transcription configuration."""

    enabled: bool = False
    backend: str = "whisper_cpp"  # "whisper_cpp", "faster_whisper", "openai_api"
    model_name: str = "tiny"  # "tiny", "base", "small"
    model_path: str = ""
    whisper_cli_exe: str = ""
    language: str = "auto"  # "auto", "en", "de", "sv", etc.
    embed_in_mp3: bool = True
    export_srt: bool = False
    export_txt: bool = False
    api_base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    api_model: str = "whisper-1"


@dataclass(frozen=True)
class ConversionOptions:
    source_path: Path
    output_path: Path | None
    preset_id: str = "lecture"
    quality: str = "4"
    channels: int = 1  # 0 = source, 1 = mono, 2 = stereo
    sample_rate: str = "44100"
    audio_filter: str = ""
    force: bool = False
    allow_cloud_download: bool = False
    left_channel_only: bool = False
    workers: int = 2
    ffmpeg_exe: str = "ffmpeg"
    output_format: str = "mp3"
    # Lossless archive pipeline.  The FLAC archive is an unprocessed source
    # master by default; the selected lossy format remains the small output.
    keep_flac: bool = True
    flac_compression: str = "5"
    archive_apply_filters: bool = False
    delete_wav_after_verify: bool = True
    naming_mode: str = "source"
    naming_pattern: str = ""
    naming_start: int = 1
    naming_step: int = 1
    naming_digits: int = 1
    embed_metadata: bool = False
    metadata_template: AudioMetadata | None = None
    metadata_autofill: bool = True
    metadata_auto_track: bool = False
    metadata_track_start: int = 1
    metadata_title_from_filename: bool = True
    metadata_set_id: str = ""
    transcription: TranscriptionOptions | None = None

    @property
    def format_spec(self) -> OutputFormat:
        from chapelsound.config import get_output_format

        return get_output_format(self.output_format)

    @property
    def output_extension(self) -> str:
        return self.format_spec.extension

    @property
    def preset_display_name(self) -> str:
        from chapelsound.config import PRESET_BY_ID

        preset = PRESET_BY_ID.get(self.preset_id)
        return preset.label if preset else "Custom"

    @property
    def encode_profile(self) -> str:
        """Encoding-only cache key (metadata changes never force audio re-encode)."""
        af_norm = re.sub(r"\s+", "", self.audio_filter.strip())
        return (
            f"fmt={self.output_format}|preset={self.preset_id}|q={self.quality}"
            f"|ch={self.channels}|sr={self.sample_rate}|af={af_norm}"
            f"|left={1 if self.left_channel_only else 0}"
            f"|name={self.naming_mode}:{self.naming_pattern}"
            f":{self.naming_start}:{self.naming_step}:{self.naming_digits}"
        )
