"""Mutagen-based ID3v2.3 (MP3), Vorbis/Opus/FLAC, and MP4/M4A metadata editor."""

from __future__ import annotations

from datetime import datetime
import mimetypes
from pathlib import Path
import re

from mutagen import File as MutagenFile
from mutagen.id3 import (
    APIC,
    CHAP,
    COMM,
    CTOC,
    CTOCFlags,
    ID3,
    ID3NoHeaderError,
    PCST,
    SYLT,
    TALB,
    TCAT,
    TCON,
    TCOP,
    TDAT,
    TDES,
    TDRC,
    TGID,
    TIME,
    TIT1,
    TIT2,
    TIT3,
    TLAN,
    TPE1,
    TPE2,
    TPOS,
    TPUB,
    TRCK,
    TXXX,
    TYER,
    USLT,
    Encoding,
)
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm

from chapelsound.db import LectureIndexDB
from chapelsound.fs_utils import compute_sha256_cancellable, format_bytes
from chapelsound.models import AudioMetadata, ChapterMark


_INTERNAL_TXXX_KEYS = frozenset(
    {
        "RECORDING_DATETIME",
        "TERM",
        "LECTURE_HOUR",
        "SOURCE_SHA256",
        "CO_SPEAKER",
        "RECORDING_YEAR",
        "SOURCE_FORMAT",
        "SOURCE_FILESIZE",
        "LENGTH",
    }
)

_DATETIME_RE = re.compile(
    r"^\s*(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?"
    r"(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?)?"
)
_CHAPTER_LINE_RE = re.compile(
    r"^\s*(?:(\d+):)?(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\s+(.+?)\s*$"
)
_SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def parse_datetime_components(
    raw: str,
) -> tuple[str, str, str, str]:
    """Parse flexible date/time input into (tdrc_text, year, ddmmyy_tdat, hhmm_time)."""
    text = raw.strip()
    if not text:
        return "", "", "", ""
    m = _DATETIME_RE.match(text)
    if not m:
        return text, "", "", ""
    year = m.group(1)
    month = int(m.group(2)) if m.group(2) else None
    day = int(m.group(3)) if m.group(3) else None
    hour = int(m.group(4)) if m.group(4) else None
    minute = int(m.group(5)) if m.group(5) else None
    second = int(m.group(6)) if m.group(6) else None

    if month is not None and not (1 <= month <= 12):
        month = None
    if day is not None and not (1 <= day <= 31):
        day = None
    if hour is not None and not (0 <= hour <= 23):
        hour = None
    if minute is not None and not (0 <= minute <= 59):
        minute = None
    if second is not None and not (0 <= second <= 59):
        second = None

    tdrc = year
    tdat = ""
    if month is not None:
        tdrc += f"-{month:02d}"
        if day is not None:
            tdrc += f"-{day:02d}"
            tdat = f"{day:02d}{month:02d}"

    time_str = ""
    if hour is not None and minute is not None:
        tdrc += f"T{hour:02d}:{minute:02d}"
        time_str = f"{hour:02d}{minute:02d}"
        if second is not None:
            tdrc += f":{second:02d}"

    return tdrc, year, tdat, time_str


def datetime_from_file_mtime(path: Path) -> str:
    """Return local modification timestamp formatted as ``YYYY-MM-DD HH:MM:SS``."""
    st = path.stat()
    dt = datetime.fromtimestamp(st.st_mtime)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def format_timestamp_ms(ms: int) -> str:
    """Format milliseconds as ``HH:MM:SS`` or ``MM:SS``."""
    total_sec = max(0, ms // 1000)
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_chapters_text(chapters: list[ChapterMark]) -> str:
    """Render chapters as editable ``MM:SS Title`` / ``HH:MM:SS Title`` lines."""
    lines: list[str] = []
    for ch in chapters:
        lines.append(f"{format_timestamp_ms(ch.start_ms)} {ch.title}".strip())
    return "\n".join(lines)


def parse_chapters_text(text: str) -> list[ChapterMark]:
    """Parse ``MM:SS Title`` or ``HH:MM:SS Title`` lines into sorted ChapterMarks."""
    parsed: list[ChapterMark] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m = _CHAPTER_LINE_RE.match(stripped)
        if not m:
            continue
        hours = int(m.group(1) or 0)
        minutes = int(m.group(2))
        seconds = int(m.group(3))
        millis = int((m.group(4) or "0").ljust(3, "0")[:3])
        title = m.group(5).strip()
        start_ms = ((hours * 3600) + (minutes * 60) + seconds) * 1000 + millis
        if title:
            parsed.append(ChapterMark(start_ms=start_ms, title=title))
    parsed.sort(key=lambda c: c.start_ms)
    for i, ch in enumerate(parsed):
        if i + 1 < len(parsed):
            ch.end_ms = max(ch.start_ms + 1, parsed[i + 1].start_ms)
        else:
            ch.end_ms = ch.start_ms + 1000
    return parsed


def _srt_ts_to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)


def parse_srt_to_text_and_segments(
    srt_text: str,
) -> tuple[str, list[tuple[str, int]]]:
    """Parse SRT subtitle text into plain transcript text and (line, ms) SYLT pairs."""
    blocks = re.split(r"\r?\n\s*\r?\n", srt_text.strip())
    lines_out: list[str] = []
    segments: list[tuple[str, int]] = []
    for block in blocks:
        raw_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not raw_lines:
            continue
        ts_idx = -1
        start_ms = 0
        for i, ln in enumerate(raw_lines):
            m = _SRT_TIME_RE.search(ln)
            if m:
                ts_idx = i
                start_ms = _srt_ts_to_ms(m.group(1), m.group(2), m.group(3), m.group(4))
                break
        if ts_idx >= 0:
            text_part = " ".join(raw_lines[ts_idx + 1 :]).strip()
        else:
            text_part = " ".join(raw_lines).strip()
        if text_part:
            lines_out.append(text_part)
            segments.append((text_part, start_ms))
    return "\n".join(lines_out), segments


def export_transcript_to_srt(
    transcript: str, synced: list[tuple[str, int]] | None = None
) -> str:
    """Format SYLT segments (or plain transcript paragraphs) as SRT."""
    def _fmt_srt_ts(ms: int) -> str:
        total_sec, rem_ms = divmod(max(0, ms), 1000)
        hours, rem = divmod(total_sec, 3600)
        minutes, seconds = divmod(rem, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{rem_ms:03d}"

    entries: list[str] = []
    if synced:
        for idx, (text, start_ms) in enumerate(synced, start=1):
            next_ms = (
                synced[idx][1] if idx < len(synced) else start_ms + 4000
            )
            end_ms = max(start_ms + 500, next_ms)
            entries.append(
                f"{idx}\n{_fmt_srt_ts(start_ms)} --> {_fmt_srt_ts(end_ms)}\n{text.strip()}"
            )
        return "\n\n".join(entries) + ("\n" if entries else "")

    lines = [ln.strip() for ln in transcript.splitlines() if ln.strip()]
    for idx, ln in enumerate(lines, start=1):
        start_ms = (idx - 1) * 5000
        end_ms = idx * 5000
        entries.append(f"{idx}\n{_fmt_srt_ts(start_ms)} --> {_fmt_srt_ts(end_ms)}\n{ln}")
    return "\n\n".join(entries) + ("\n" if entries else "")


def format_meta_summary(meta: AudioMetadata) -> str:
    """Build a compact single-line summary for the SQLite index Treeview."""
    parts: list[str] = []
    if meta.term.strip():
        parts.append(meta.term.strip())
    if meta.album.strip():
        parts.append(meta.album.strip())
    elif meta.series.strip():
        parts.append(meta.series.strip())
    if meta.speaker.strip():
        parts.append(meta.speaker.strip())
    if meta.title.strip() and not parts:
        parts.append(meta.title.strip())
    if meta.transcript.strip():
        parts.append("[Transcript]")
    if meta.chapters:
        parts.append(f"[{len(meta.chapters)} ch]")
    return " | ".join(parts)


def _guess_image_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return mime
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        return "image/jpeg"
    if suffix == ".png":
        return "image/png"
    return "image/jpeg"


def _first_frame_text(tags: ID3, frame_id: str) -> str:
    frame = tags.get(frame_id)
    if frame is None:
        return ""
    text = getattr(frame, "text", None)
    if isinstance(text, list) and text:
        return str(text[0])
    if text is not None:
        return str(text)
    return ""


def _read_id3_metadata(path: Path) -> AudioMetadata:
    try:
        tags = ID3(str(path))
    except ID3NoHeaderError:
        return AudioMetadata()

    meta = AudioMetadata()
    meta.title = _first_frame_text(tags, "TIT2")
    meta.speaker = _first_frame_text(tags, "TPE1")
    meta.album = _first_frame_text(tags, "TALB")
    meta.album_artist = _first_frame_text(tags, "TPE2")
    meta.track_number = _first_frame_text(tags, "TRCK")
    meta.disc_number = _first_frame_text(tags, "TPOS")
    meta.genre = _first_frame_text(tags, "TCON")
    meta.publisher = _first_frame_text(tags, "TPUB")
    meta.copyright_text = _first_frame_text(tags, "TCOP")
    meta.language = _first_frame_text(tags, "TLAN")

    comm_frames = tags.getall("COMM")
    if comm_frames:
        txt = getattr(comm_frames[0], "text", None)
        meta.comment = str(txt[0]) if isinstance(txt, list) and txt else str(txt or "")

    txxx_map: dict[str, str] = {}
    for frame in tags.getall("TXXX"):
        desc = str(getattr(frame, "desc", "") or "").strip()
        vals = getattr(frame, "text", [])
        val = str(vals[0]) if isinstance(vals, list) and vals else str(vals or "")
        if desc:
            txxx_map[desc] = val

    meta.term = txxx_map.get("TERM", "")
    tit1 = _first_frame_text(tags, "TIT1")
    if meta.term and tit1 == meta.term:
        meta.series = ""
        meta.mirror_term_to_group = True
    else:
        meta.series = tit1
        meta.mirror_term_to_group = bool(not tit1 and meta.term) if meta.term else True

    meta.lecture_hour = txxx_map.get("LECTURE_HOUR") or _first_frame_text(tags, "TIT3")
    meta.source_sha256 = txxx_map.get("SOURCE_SHA256", "")
    meta.co_speaker = txxx_map.get("CO_SPEAKER", "")
    meta.recording_year = txxx_map.get("RECORDING_YEAR", "")
    meta.source_format = txxx_map.get("SOURCE_FORMAT", "")
    meta.source_filesize = txxx_map.get("SOURCE_FILESIZE", "")
    meta.duration = txxx_map.get("LENGTH", "")

    rec_dt = txxx_map.get("RECORDING_DATETIME", "")
    if rec_dt:
        meta.datetime_str = rec_dt
    else:
        tdrc = _first_frame_text(tags, "TDRC")
        if tdrc:
            meta.datetime_str = tdrc
        else:
            tyer = _first_frame_text(tags, "TYER")
            tdat = _first_frame_text(tags, "TDAT")
            ttim = _first_frame_text(tags, "TIME")
            dt_str = tyer
            if tyer and len(tdat) == 4:
                dt_str = f"{tyer}-{tdat[2:4]}-{tdat[0:2]}"
            if dt_str and len(ttim) == 4:
                dt_str = f"{dt_str} {ttim[0:2]}:{ttim[2:4]}"
            meta.datetime_str = dt_str

    meta.custom_tags = {
        k: v for k, v in txxx_map.items() if k not in _INTERNAL_TXXX_KEYS
    }

    apics = tags.getall("APIC")
    if apics:
        ap = apics[0]
        meta.cover_art_info = f"{ap.mime} ({format_bytes(len(ap.data))})"

    uslts = tags.getall("USLT")
    if uslts:
        meta.transcript = str(getattr(uslts[0], "text", "") or "")

    sylts = tags.getall("SYLT")
    if sylts:
        raw_pairs = getattr(sylts[0], "text", []) or []
        meta.synced_lyrics = [(str(t), int(ms)) for t, ms in raw_pairs]

    chapters: list[ChapterMark] = []
    for frame in tags.getall("CHAP"):
        ch_title = ""
        for sub in getattr(frame, "sub_frames", {}).values():
            if getattr(sub, "FrameID", "") == "TIT2":
                t_vals = getattr(sub, "text", [])
                ch_title = str(t_vals[0]) if t_vals else ""
                break
        chapters.append(
            ChapterMark(
                start_ms=int(getattr(frame, "start_time", 0)),
                end_ms=int(getattr(frame, "end_time", 0)),
                title=ch_title or str(getattr(frame, "element_id", "")),
            )
        )
    chapters.sort(key=lambda c: c.start_ms)
    meta.chapters = chapters

    pcsts = tags.getall("PCST")
    meta.podcast_mode = bool(pcsts) or bool(tags.getall("TGID"))
    meta.podcast_category = _first_frame_text(tags, "TCAT")
    tdes = tags.getall("TDES")
    if tdes:
        t_vals = getattr(tdes[0], "text", [])
        meta.podcast_desc = str(t_vals[0]) if t_vals else ""

    return meta


def _set_or_del_text_frame(
    tags: ID3, frame_id: str, frame_cls: type, value: str
) -> None:
    tags.delall(frame_id)
    if value.strip():
        tags.add(frame_cls(encoding=Encoding.UTF8, text=[value.strip()]))


def _set_or_del_txxx(tags: ID3, desc: str, value: str) -> None:
    kept = [f for f in tags.getall("TXXX") if getattr(f, "desc", "") != desc]
    tags.delall("TXXX")
    for f in kept:
        tags.add(f)
    if value.strip():
        tags.add(TXXX(encoding=Encoding.UTF8, desc=desc, text=[value.strip()]))


def _write_id3_metadata(
    path: Path,
    meta: AudioMetadata,
    *,
    fields_to_write: set[str] | None = None,
    custom_tags_mode: str = "replace",
    audio_duration_ms: int | None = None,
) -> None:
    try:
        tags = ID3(str(path))
    except ID3NoHeaderError:
        tags = ID3()

    def _wanted(name: str) -> bool:
        return fields_to_write is None or name in fields_to_write

    if _wanted("title"):
        _set_or_del_text_frame(tags, "TIT2", TIT2, meta.title)
    if _wanted("speaker"):
        _set_or_del_text_frame(tags, "TPE1", TPE1, meta.speaker)
    if _wanted("album"):
        _set_or_del_text_frame(tags, "TALB", TALB, meta.album)
    if _wanted("album_artist"):
        _set_or_del_text_frame(tags, "TPE2", TPE2, meta.album_artist)

    if _wanted("term") or _wanted("series") or _wanted("mirror_term_to_group"):
        if _wanted("term"):
            _set_or_del_txxx(tags, "TERM", meta.term)
        group_val = meta.series.strip()
        if not group_val and meta.mirror_term_to_group and meta.term.strip():
            group_val = meta.term.strip()
        if _wanted("series") or _wanted("mirror_term_to_group") or _wanted("term"):
            _set_or_del_text_frame(tags, "TIT1", TIT1, group_val)

    if _wanted("datetime_str"):
        raw_dt = meta.datetime_str.strip()
        _set_or_del_txxx(tags, "RECORDING_DATETIME", raw_dt)
        tags.delall("TDRC")
        tags.delall("TYER")
        tags.delall("TDAT")
        tags.delall("TIME")
        if raw_dt:
            tdrc, year, tdat, hhmm = parse_datetime_components(raw_dt)
            if tdrc:
                tags.add(TDRC(encoding=Encoding.UTF8, text=[tdrc]))
            if year:
                tags.add(TYER(encoding=Encoding.UTF8, text=[year]))
            if tdat:
                tags.add(TDAT(encoding=Encoding.UTF8, text=[tdat]))
            if hhmm:
                tags.add(TIME(encoding=Encoding.UTF8, text=[hhmm]))

    if _wanted("lecture_hour"):
        _set_or_del_txxx(tags, "LECTURE_HOUR", meta.lecture_hour)
        _set_or_del_text_frame(tags, "TIT3", TIT3, meta.lecture_hour)

    if _wanted("track_number"):
        _set_or_del_text_frame(tags, "TRCK", TRCK, meta.track_number)
    if _wanted("disc_number"):
        _set_or_del_text_frame(tags, "TPOS", TPOS, meta.disc_number)
    if _wanted("genre"):
        _set_or_del_text_frame(tags, "TCON", TCON, meta.genre)
    if _wanted("publisher"):
        _set_or_del_text_frame(tags, "TPUB", TPUB, meta.publisher)
    if _wanted("copyright_text"):
        _set_or_del_text_frame(tags, "TCOP", TCOP, meta.copyright_text)
    if _wanted("language"):
        _set_or_del_text_frame(tags, "TLAN", TLAN, meta.language)

    if _wanted("comment"):
        tags.delall("COMM")
        if meta.comment.strip():
            tags.add(
                COMM(
                    encoding=Encoding.UTF8,
                    lang=(meta.language.strip()[:3] or "eng"),
                    desc="",
                    text=[meta.comment.strip()],
                )
            )

    if _wanted("source_sha256") and meta.source_sha256.strip():
        _set_or_del_txxx(tags, "SOURCE_SHA256", meta.source_sha256)

    if _wanted("co_speaker"):
        _set_or_del_txxx(tags, "CO_SPEAKER", meta.co_speaker)
    if _wanted("recording_year"):
        _set_or_del_txxx(tags, "RECORDING_YEAR", meta.recording_year)
    if _wanted("source_format"):
        _set_or_del_txxx(tags, "SOURCE_FORMAT", meta.source_format)
    if _wanted("source_filesize"):
        _set_or_del_txxx(tags, "SOURCE_FILESIZE", meta.source_filesize)
    if _wanted("duration"):
        _set_or_del_txxx(tags, "LENGTH", meta.duration)

    if _wanted("cover_art_path"):
        if meta.cover_art_path == "__CLEAR__":
            tags.delall("APIC")
        elif meta.cover_art_path.strip():
            art_path = Path(meta.cover_art_path.strip())
            if art_path.is_file():
                tags.delall("APIC")
                tags.add(
                    APIC(
                        encoding=Encoding.UTF8,
                        mime=_guess_image_mime(art_path),
                        type=3,
                        desc="Cover",
                        data=art_path.read_bytes(),
                    )
                )
        elif fields_to_write is None and not meta.cover_art_info:
            tags.delall("APIC")

    if _wanted("transcript"):
        tags.delall("USLT")
        if meta.transcript.strip():
            tags.add(
                USLT(
                    encoding=Encoding.UTF8,
                    lang=(meta.language.strip()[:3] or "eng"),
                    desc="",
                    text=meta.transcript,
                )
            )

    if _wanted("synced_lyrics"):
        tags.delall("SYLT")
        if meta.synced_lyrics:
            tags.add(
                SYLT(
                    encoding=Encoding.UTF8,
                    lang=(meta.language.strip()[:3] or "eng"),
                    format=2,  # milliseconds
                    type=1,  # lyrics / speech transcript
                    desc="",
                    text=[(t, int(ms)) for t, ms in meta.synced_lyrics],
                )
            )

    if _wanted("chapters"):
        tags.delall("CHAP")
        tags.delall("CTOC")
        if meta.chapters:
            sorted_ch = sorted(meta.chapters, key=lambda c: c.start_ms)
            child_ids: list[str] = []
            for idx, ch in enumerate(sorted_ch):
                el_id = f"chp{idx + 1}"
                child_ids.append(el_id)
                end_ms = ch.end_ms
                if end_ms is None:
                    if idx + 1 < len(sorted_ch):
                        end_ms = max(ch.start_ms + 1, sorted_ch[idx + 1].start_ms)
                    elif audio_duration_ms and audio_duration_ms > ch.start_ms:
                        end_ms = audio_duration_ms
                    else:
                        end_ms = ch.start_ms + 1000
                tags.add(
                    CHAP(
                        element_id=el_id,
                        start_time=max(0, int(ch.start_ms)),
                        end_time=max(1, int(end_ms)),
                        sub_frames=[TIT2(encoding=Encoding.UTF8, text=[ch.title])],
                    )
                )
            tags.add(
                CTOC(
                    element_id="toc",
                    flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED,
                    child_element_ids=child_ids,
                    sub_frames=[
                        TIT2(encoding=Encoding.UTF8, text=["Table of Contents"])
                    ],
                )
            )

    if _wanted("podcast_mode"):
        tags.delall("PCST")
        tags.delall("TGID")
        tags.delall("TCAT")
        tags.delall("TDES")
        if meta.podcast_mode:
            tags.add(PCST(value=1))
            guid = meta.source_sha256.strip() or path.stem
            tags.add(TGID(encoding=Encoding.UTF8, text=[guid]))
            if meta.podcast_category.strip():
                tags.add(
                    TCAT(encoding=Encoding.UTF8, text=[meta.podcast_category.strip()])
                )
            desc_val = meta.podcast_desc.strip() or meta.comment.strip()
            if desc_val:
                tags.add(TDES(encoding=Encoding.UTF8, text=[desc_val]))

    if _wanted("custom_tags"):
        existing_txxx = list(tags.getall("TXXX"))
        preserved = [
            f
            for f in existing_txxx
            if getattr(f, "desc", "") in _INTERNAL_TXXX_KEYS
            or (
                custom_tags_mode == "merge"
                and getattr(f, "desc", "") not in meta.custom_tags
            )
        ]
        tags.delall("TXXX")
        for f in preserved:
            tags.add(f)
        for key, val in meta.custom_tags.items():
            clean_key = key.strip()
            if not clean_key or clean_key in _INTERNAL_TXXX_KEYS:
                continue
            if str(val).strip():
                tags.add(
                    TXXX(
                        encoding=Encoding.UTF8,
                        desc=clean_key,
                        text=[str(val).strip()],
                    )
                )

    # Save explicitly as ID3v2.3 for broad hardware/Windows/car player compatibility
    tags.save(str(path), v2_version=3)


def _read_vorbis_metadata(path: Path) -> AudioMetadata:
    audio = MutagenFile(str(path))
    meta = AudioMetadata()
    if audio is None or audio.tags is None:
        return meta
    tags = audio.tags

    def _get(k: str) -> str:
        vals = tags.get(k) or tags.get(k.lower())
        return str(vals[0]) if vals else ""

    meta.title = _get("TITLE")
    meta.speaker = _get("ARTIST")
    meta.album = _get("ALBUM")
    meta.album_artist = _get("ALBUMARTIST")
    meta.term = _get("TERM")
    group = _get("GROUPING")
    if meta.term and group == meta.term:
        meta.series = ""
        meta.mirror_term_to_group = True
    else:
        meta.series = group
    meta.datetime_str = _get("DATE")
    meta.lecture_hour = _get("LECTURE_HOUR")
    meta.track_number = _get("TRACKNUMBER")
    meta.disc_number = _get("DISCNUMBER")
    meta.genre = _get("GENRE")
    meta.publisher = _get("PUBLISHER")
    meta.copyright_text = _get("COPYRIGHT")
    meta.language = _get("LANGUAGE")
    meta.comment = _get("COMMENT")
    meta.source_sha256 = _get("SOURCE_SHA256")
    meta.co_speaker = _get("CO_SPEAKER")
    meta.recording_year = _get("RECORDING_YEAR")
    meta.source_format = _get("SOURCE_FORMAT")
    meta.source_filesize = _get("SOURCE_FILESIZE")
    meta.duration = _get("LENGTH")
    meta.transcript = _get("LYRICS")

    known = {
        "TITLE",
        "ARTIST",
        "ALBUM",
        "ALBUMARTIST",
        "GROUPING",
        "TERM",
        "DATE",
        "LECTURE_HOUR",
        "TRACKNUMBER",
        "DISCNUMBER",
        "GENRE",
        "PUBLISHER",
        "COPYRIGHT",
        "LANGUAGE",
        "COMMENT",
        "SOURCE_SHA256",
        "CO_SPEAKER",
        "RECORDING_YEAR",
        "SOURCE_FORMAT",
        "SOURCE_FILESIZE",
        "LENGTH",
        "LYRICS",
    }
    for k, v in tags.items():
        up = str(k).upper()
        if up not in known and v:
            meta.custom_tags[str(k)] = str(v[0])
    return meta


def _write_vorbis_metadata(
    path: Path,
    meta: AudioMetadata,
    *,
    fields_to_write: set[str] | None = None,
    custom_tags_mode: str = "replace",
) -> None:
    audio = MutagenFile(str(path))
    if audio is None:
        raise ValueError(f"Unsupported audio file: {path}")
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags

    def _wanted(name: str) -> bool:
        return fields_to_write is None or name in fields_to_write

    def _set(key: str, val: str) -> None:
        if val.strip():
            tags[key] = [val.strip()]
        elif key in tags:
            del tags[key]

    mapping = (
        ("title", "TITLE", meta.title),
        ("speaker", "ARTIST", meta.speaker),
        ("album", "ALBUM", meta.album),
        ("album_artist", "ALBUMARTIST", meta.album_artist),
        ("term", "TERM", meta.term),
        ("datetime_str", "DATE", meta.datetime_str),
        ("lecture_hour", "LECTURE_HOUR", meta.lecture_hour),
        ("track_number", "TRACKNUMBER", meta.track_number),
        ("disc_number", "DISCNUMBER", meta.disc_number),
        ("genre", "GENRE", meta.genre),
        ("publisher", "PUBLISHER", meta.publisher),
        ("copyright_text", "COPYRIGHT", meta.copyright_text),
        ("language", "LANGUAGE", meta.language),
        ("comment", "COMMENT", meta.comment),
        ("transcript", "LYRICS", meta.transcript),
        ("co_speaker", "CO_SPEAKER", meta.co_speaker),
        ("recording_year", "RECORDING_YEAR", meta.recording_year),
        ("source_format", "SOURCE_FORMAT", meta.source_format),
        ("source_filesize", "SOURCE_FILESIZE", meta.source_filesize),
        ("duration", "LENGTH", meta.duration),
    )
    for field_name, vorbis_key, value in mapping:
        if _wanted(field_name):
            _set(vorbis_key, value)
    if _wanted("series") or _wanted("term") or _wanted("mirror_term_to_group"):
        group_val = meta.series.strip()
        if not group_val and meta.mirror_term_to_group and meta.term.strip():
            group_val = meta.term.strip()
        _set("GROUPING", group_val)
    if _wanted("source_sha256") and meta.source_sha256.strip():
        _set("SOURCE_SHA256", meta.source_sha256)
    if _wanted("custom_tags"):
        if custom_tags_mode == "replace":
            reserved = {k for _, k, _ in mapping} | {"GROUPING", "SOURCE_SHA256"}
            for existing_key in list(tags.keys()):
                if str(existing_key).upper() not in reserved:
                    del tags[existing_key]
        for k, v in meta.custom_tags.items():
            if k.strip():
                _set(k.strip(), str(v))
    audio.save()


def _read_mp4_metadata(path: Path) -> AudioMetadata:
    mp4 = MP4(str(path))
    meta = AudioMetadata()
    if mp4.tags is None:
        return meta
    tags = mp4.tags

    def _get(atom: str) -> str:
        vals = tags.get(atom)
        return str(vals[0]) if vals else ""

    def _get_ff(name: str) -> str:
        vals = tags.get(f"----:com.apple.iTunes:{name}")
        if not vals:
            return ""
        raw = vals[0]
        return raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)

    meta.title = _get("\xa9nam")
    meta.speaker = _get("\xa9ART")
    meta.album = _get("\xa9alb")
    meta.album_artist = _get("aART")
    meta.term = _get_ff("TERM")
    grp = _get("\xa9grp")
    if meta.term and grp == meta.term:
        meta.series = ""
        meta.mirror_term_to_group = True
    else:
        meta.series = grp
    meta.datetime_str = _get("\xa9day")
    meta.lecture_hour = _get_ff("LECTURE_HOUR")
    meta.genre = _get("\xa9gen")
    meta.comment = _get("\xa9cmt")
    meta.copyright_text = _get("cprt")
    meta.transcript = _get("\xa9lyr")
    meta.source_sha256 = _get_ff("SOURCE_SHA256")
    meta.co_speaker = _get_ff("CO_SPEAKER")
    meta.recording_year = _get_ff("RECORDING_YEAR")
    meta.source_format = _get_ff("SOURCE_FORMAT")
    meta.source_filesize = _get_ff("SOURCE_FILESIZE")
    meta.duration = _get_ff("LENGTH")
    trkn = tags.get("trkn")
    if trkn and isinstance(trkn[0], tuple):
        num, tot = trkn[0]
        meta.track_number = f"{num}/{tot}" if tot else str(num)
    disk = tags.get("disk")
    if disk and isinstance(disk[0], tuple):
        num, tot = disk[0]
        meta.disc_number = f"{num}/{tot}" if tot else str(num)
    if "covr" in tags and tags["covr"]:
        meta.cover_art_info = f"Embedded cover ({format_bytes(len(bytes(tags['covr'][0])))})"
    return meta


def _parse_tuple_pair(raw: str) -> tuple[int, int] | None:
    text = raw.strip()
    if not text:
        return None
    if "/" in text:
        a, _, b = text.partition("/")
        try:
            return max(0, int(a.strip())), max(0, int(b.strip()))
        except ValueError:
            return None
    try:
        return max(0, int(text)), 0
    except ValueError:
        return None


def _write_mp4_metadata(
    path: Path,
    meta: AudioMetadata,
    *,
    fields_to_write: set[str] | None = None,
) -> None:
    mp4 = MP4(str(path))
    if mp4.tags is None:
        mp4.add_tags()
    tags = mp4.tags

    def _wanted(name: str) -> bool:
        return fields_to_write is None or name in fields_to_write

    def _set(atom: str, val: str) -> None:
        if val.strip():
            tags[atom] = [val.strip()]
        elif atom in tags:
            del tags[atom]

    def _set_ff(name: str, val: str) -> None:
        key = f"----:com.apple.iTunes:{name}"
        if val.strip():
            tags[key] = [MP4FreeForm(val.strip().encode("utf-8"))]
        elif key in tags:
            del tags[key]

    for f_name, atom, val in (
        ("title", "\xa9nam", meta.title),
        ("speaker", "\xa9ART", meta.speaker),
        ("album", "\xa9alb", meta.album),
        ("album_artist", "aART", meta.album_artist),
        ("datetime_str", "\xa9day", meta.datetime_str),
        ("genre", "\xa9gen", meta.genre),
        ("comment", "\xa9cmt", meta.comment),
        ("copyright_text", "cprt", meta.copyright_text),
        ("transcript", "\xa9lyr", meta.transcript),
    ):
        if _wanted(f_name):
            _set(atom, val)

    if _wanted("term"):
        _set_ff("TERM", meta.term)
    if _wanted("series") or _wanted("term") or _wanted("mirror_term_to_group"):
        group_val = meta.series.strip()
        if not group_val and meta.mirror_term_to_group and meta.term.strip():
            group_val = meta.term.strip()
        _set("\xa9grp", group_val)
    if _wanted("lecture_hour"):
        _set_ff("LECTURE_HOUR", meta.lecture_hour)
    if _wanted("source_sha256") and meta.source_sha256.strip():
        _set_ff("SOURCE_SHA256", meta.source_sha256)
    if _wanted("co_speaker"):
        _set_ff("CO_SPEAKER", meta.co_speaker)
    if _wanted("recording_year"):
        _set_ff("RECORDING_YEAR", meta.recording_year)
    if _wanted("source_format"):
        _set_ff("SOURCE_FORMAT", meta.source_format)
    if _wanted("source_filesize"):
        _set_ff("SOURCE_FILESIZE", meta.source_filesize)
    if _wanted("duration"):
        _set_ff("LENGTH", meta.duration)
    if _wanted("track_number"):
        pair = _parse_tuple_pair(meta.track_number)
        if pair:
            tags["trkn"] = [pair]
        elif "trkn" in tags:
            del tags["trkn"]
    if _wanted("disc_number"):
        pair = _parse_tuple_pair(meta.disc_number)
        if pair:
            tags["disk"] = [pair]
        elif "disk" in tags:
            del tags["disk"]
    if _wanted("cover_art_path"):
        if meta.cover_art_path == "__CLEAR__":
            tags.pop("covr", None)
        elif meta.cover_art_path.strip():
            art_path = Path(meta.cover_art_path.strip())
            if art_path.is_file():
                fmt = (
                    MP4Cover.FORMAT_PNG
                    if art_path.suffix.lower() == ".png"
                    else MP4Cover.FORMAT_JPEG
                )
                tags["covr"] = [MP4Cover(art_path.read_bytes(), imageformat=fmt)]
    mp4.save()


def read_audio_metadata(path: Path) -> AudioMetadata:
    """Read metadata tags from MP3, OGG, Opus, FLAC, or M4A using Mutagen."""
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        return _read_id3_metadata(path)
    if suffix in (".m4a", ".mp4", ".aac"):
        return _read_mp4_metadata(path)
    if suffix in (".ogg", ".opus", ".flac"):
        return _read_vorbis_metadata(path)
    return AudioMetadata()


def write_audio_metadata(
    path: Path,
    meta: AudioMetadata,
    *,
    fields_to_write: set[str] | None = None,
    custom_tags_mode: str = "replace",
) -> None:
    """Write metadata tags to MP3 (ID3v2.3), Vorbis/Opus/FLAC, or M4A."""
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        duration_ms: int | None = None
        try:
            mp3_info = MP3(str(path)).info
            if mp3_info and getattr(mp3_info, "length", 0) > 0:
                duration_ms = int(mp3_info.length * 1000)
        except Exception:
            duration_ms = None
        _write_id3_metadata(
            path,
            meta,
            fields_to_write=fields_to_write,
            custom_tags_mode=custom_tags_mode,
            audio_duration_ms=duration_ms,
        )
        return
    if suffix in (".m4a", ".mp4", ".aac"):
        _write_mp4_metadata(path, meta, fields_to_write=fields_to_write)
        return
    if suffix in (".ogg", ".opus", ".flac"):
        _write_vorbis_metadata(
            path,
            meta,
            fields_to_write=fields_to_write,
            custom_tags_mode=custom_tags_mode,
        )
        return
    raise ValueError(f"Metadata editing is not supported for {suffix or 'unknown'} files")


def apply_metadata_to_file_and_sync_db(
    path: Path,
    meta: AudioMetadata,
    db: LectureIndexDB | None = None,
    *,
    set_id: str | None = None,
    fields_to_write: set[str] | None = None,
    custom_tags_mode: str = "replace",
) -> tuple[int, str]:
    """Write tags to disk, recompute output SHA-256, and sync LectureIndexDB.

    Syncing ``mp3_size`` and ``mp3_checksum`` immediately prevents ``Verify
    Checksums`` from misclassifying tagged MP3s as ``MP3 ALTERED``.
    """
    write_audio_metadata(
        path,
        meta,
        fields_to_write=fields_to_write,
        custom_tags_mode=custom_tags_mode,
    )
    final_meta = read_audio_metadata(path) if fields_to_write is not None else meta
    mp3_size = path.stat().st_size
    mp3_checksum = compute_sha256_cancellable(path) or ""
    if db is not None:
        db.update_records_for_mp3(
            str(path),
            mp3_size,
            mp3_checksum,
            set_id=set_id,
            meta_summary=format_meta_summary(final_meta),
        )
    return mp3_size, mp3_checksum
