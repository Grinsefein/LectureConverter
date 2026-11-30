# ChapelSound — LectureConverter

A desktop audio conversion, integrity-indexing, ID3 tagging, and optional transcription tool tailored for church/lecture recordings (e.g. Behringer XR16 / X Air Edit `.wav` recordings).

## Features

- **Simple & Advanced Modes**: Quick one-click WAV → MP3 conversion in Simple Mode, or full control over presets, output formats (`MP3`, `Opus`, `M4A/AAC`, `OGG Vorbis`, `FLAC`), custom naming patterns (`#`, `{name}`), and parallel workers in Advanced Mode.
- **Behringer XR16 Audio Presets**: Speech cleanup, dynamic leveling for handheld Q&A, worship stereo hi-fi, and a **Left channel only** (`pan=mono|c0=c0`) option so single-sided stereo mic recordings don't lose 6 dB.
- **Cloud-Placeholder Protection**: Detects OneDrive Files On-Demand (`WINDOWS_CLOUD_PLACEHOLDER_ATTRS`) and macOS `SF_DATALESS` placeholders so scanning never triggers gigabyte downloads unexpectedly.
- **SQLite Integrity & Rename Index**: Tracks SHA-256 checksums for WAV and MP3 files, detects modified sources/outputs, preserves `renamed_wav_only` links across scans, and exposes one-click *"Rename Old MP3 to Match WAV"*.
- **Mutagen ID3v2.3 Metadata, Sets/Albums & Terms**:
  - Edit **DateTime** (`TYER`/`TDAT`/`TIME` + lossless `TXXX:RECORDING_DATETIME`), **Speaker** (`TPE1`), **Lecture Series / Album** (`TALB`), **Term** (`Fall Term`, `Winter Term`, `Spring Term`, `Summer Term` + custom, optionally mirrored to `TIT1`), **Genre** (`TCON`), **Lecture Hour** (`TIT3` + `TXXX:LECTURE_HOUR`), **Track / Disc #** (`TRCK` / `TPOS`), **Cover Art** (`APIC`), **Language** (`TLAN`), **Podcast flags** (`PCST`/`TDES`/`TGID`/`TCAT`), **Chapters** (`CHAP`/`CTOC`), **Transcripts** (`USLT`/`SYLT`), **Source WAV SHA-256** (`TXXX:SOURCE_SHA256`), and arbitrary **Custom `TXXX` tags**.
  - Create and reuse **Sets / Albums** in SQLite and auto-number multi-track batches without flagging tagged MP3s as `MP3 ALTERED`.
- **Optional Low-RAM Transcription**: Supports external `whisper-cli` (`whisper.cpp`, ~270–500 MB RAM for `tiny`/`base`), optional `faster-whisper` (`int8` + VAD), or an opt-in OpenAI-compatible transcription API, embedding results directly into MP3 `USLT`/`SYLT` frames and exporting `.srt`/`.txt`.

## Installation

```bash
pip install -e .
```

Optional extras:

```bash
# Local faster-whisper backend (optional)
pip install -e ".[transcribe]"

# Development & test tools
pip install -e ".[dev]"
```

Requires `ffmpeg` (and `ffprobe`) in `PATH` or in `./bin/`.

## Running

```bash
python run_chapelsound.py
# or
python -m chapelsound
```

## Running Tests

With `pytest`:
```bash
pytest -v
```

Or using Python's built-in `unittest` (no extra test runner required):
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
