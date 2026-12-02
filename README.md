# ChapelSound — LectureConverter

A desktop audio conversion, integrity-indexing, ID3 tagging, and optional transcription tool tailored for church/lecture recordings (e.g. Behringer XR16 / X Air Edit `.wav` recordings).

## Features

- **Tabbed Simple & Advanced UI**: **Convert**, **Library**, **Log** and **Settings** tabs. Simple Mode is a friendly one-click WAV → MP3 workflow; **Advanced settings** adds presets, output formats (`MP3`, `Opus`, `M4A/AAC`, `OGG Vorbis`, `FLAC`), quality, custom naming patterns (`#`, `{name}`), parallel speed and archiving options.
- **Behringer XR16 Audio Presets**: Speech cleanup, dynamic leveling for handheld Q&A, worship stereo hi-fi, and a **Left channel only** (`pan=mono|c0=c0`) option so single-sided stereo mic recordings don't lose 6 dB.
- **Cloud-Placeholder Protection**: Detects OneDrive Files On-Demand (`WINDOWS_CLOUD_PLACEHOLDER_ATTRS`) and macOS `SF_DATALESS` placeholders so scanning never triggers gigabyte downloads unexpectedly.
- **SQLite Integrity & Rename Index**: Tracks SHA-256 checksums for WAV and MP3 files, detects modified sources/outputs, preserves `renamed_wav_only` links across scans, and exposes one-click *"Rename Old MP3 to Match WAV"*. An optional always-on background monitor compares source size/mtime against the index and rescans only when files are new, changed, missing, restored, or unhashed.
- **Mutagen ID3v2.3 Metadata, Sets/Albums & Terms**:
  - Edit **DateTime** (`TYER`/`TDAT`/`TIME` + lossless `TXXX:RECORDING_DATETIME`), **Speaker** (`TPE1`), **Co-Speaker** (`TXXX:CO_SPEAKER`), **Lecture Series / Album** (`TALB`), **Term** (`Fall Term`, `Winter Term`, `Spring Term`, `Summer Term` + custom, optionally mirrored to `TIT1`), **Genre** (`TCON`), **Lecture Hour** (`TIT3` + `TXXX:LECTURE_HOUR`), **Track / Disc #** (`TRCK` / `TPOS`), **Cover Art** (`APIC`), **Language** (`TLAN`), **Podcast flags** (`PCST`/`TDES`/`TGID`/`TCAT`), **Chapters** (`CHAP`/`CTOC`), **Transcripts** (`USLT`/`SYLT`), **Source WAV SHA-256** (`TXXX:SOURCE_SHA256`), derived source fields (`RECORDING_YEAR`, `SOURCE_FORMAT`, `SOURCE_FILESIZE`, `LENGTH`), and arbitrary **Custom `TXXX` tags**.
  - Create and reuse **Sets / Albums** in SQLite and auto-number multi-track batches without flagging tagged MP3s as `MP3 ALTERED`.
- **Optional Low-RAM Transcription**: Supports external `whisper-cli` (`whisper.cpp`, ~270–500 MB RAM for `tiny`/`base`), optional `faster-whisper` (`int8` + VAD), or an opt-in OpenAI-compatible transcription API, embedding results directly into MP3 `USLT`/`SYLT` frames and exporting `.srt`/`.txt`.
- **Auto Namer (WAV Import & Organization)**: Standalone workflow (accessible via **Auto Namer…** or the **Auto Namer** menu) that scans a source/SD folder, classifies recordings, proposes structured folder/file names from SQLite series mappings, lookup tables, and existing recordings, lets you review/edit everything in an Inspection Pane, and runs an explicit **rename → convert → verify → delete** pipeline with size + SHA-256 verification. Includes a **Series Manager**, a <1 minute auto-DELETE safety cap, a persisted **Needs editing** queue for files that must be repaired manually, folder shortcuts, and source-drive eject.
- **Inline help everywhere**: Hover tooltips on the main controls, Auto Namer rows, settings, and every Library table column, in addition to the pop-up Markdown manual.
- **Verified FLAC + MP3 dual output**: Produces a small MP3 plus a lightly compressed lossless FLAC master. Originals are **kept by default**; if you enable deletion, the source WAV is removed only after the FLAC decodes to identical PCM samples and the MP3 passes duration/loudness/envelope checks. The index then re-keys the record to the FLAC. The same engine runs as an Auto Namer post-process.
- **Audio Content Checker**: Measures integrated loudness (LUFS), true peak (dBTP), and loudness range with ffmpeg `loudnorm`, flags quiet/loud/clipping outliers against a configurable target (±3 LU by default), and reports the batch loudness spread. Available under **Tools** and in the Auto Namer; it never modifies audio.

## Documentation

The full user manual lives in [`docs/USER_MANUAL.md`](docs/USER_MANUAL.md). It is also available in the app via **Help → User Manual** (**F1**) and **Help → Open Manual as HTML**.

## Auto Namer

The Auto Namer organizes incoming `.wav` recordings. It copies and verifies sources, can build verified FLAC + MP3 outputs, and writes Album/Series tags (including cascading retags when a series is renamed). Source audio is never overwritten.

### Recording Types & Classification
Recordings are matched against `namer_filename_regex` (default `^REC(?P<date>\d{8})[_-]?(?P<time>\d{6})\.wav$`, case-insensitive) and classified in order:
1. **`D` (Do Not Use — Unused / Delete)**: Assigned automatically if the filename does not match the regex (timestamp falls back to file `mtime`), if the file was previously marked **Unused** in SQLite (`namer_unused`), or if it is shorter than `namer_min_keep_seconds` (default 60 seconds, `0` disables). Duration-unknown files are kept.
2. **`T` (Testimony)**: Duration `< namer_testimony_max_seconds` (default `900` s / 15 min).
3. **`S` (Sunday Service Lecture)**: Recorded on a Sunday (`weekday() == 6`).
4. **`L` (Lecture)**: All other matched recordings.

### Naming Rules
- **Lecture (`L`)**: `w{WW} {Series}/{Mmm}{DD}_hour{H}_{SeriesCamel}_{NN}[_{Description}].wav` (ISO Monday-start week `{WW}`, fixed English `{Mmm}`, and `_NN` continuing from disk + current batch). Checking **Cross-week** uses `!{Series}` as the folder and counts `_NN` across all folders for that series.
- **Sunday Service (`S`)**: `!SundayServices/{Mmm}{DD}_SundayServices[_{Description}].wav`.
- **Testimony (`T`)**: `{Mmm}{DD}_Testimony_{Name}.wav` (with `_2`, `_3`, … on same-day name collisions). Copied to both the public testimony folder and the archive folder (or archive-only when **Archive immediately** is checked).
- **Protected Parts**: Editing `{Mmm}{DD}`, `w{WW}` (when not cross-week), or `hour{H}` in the Inspection Pane reverts that protected token; `!` in cross-week folders can be removed freely.
- **Live renumbering**: Editing the `_{NN}` number updates the row's track tag and renumbers the later lectures in the same folder. Editing the description updates the title tag.
- **Needs editing**: Tick **Needs edit** (with an optional note) to park a file for manual repair; it is stored in SQLite and skipped by the pipeline until cleared.
- **Safety**: Existing destination files are never overwritten (collisions receive ` (2)`, ` (3)`, …). The pipeline is explicit: **1 Rename** (copy + SHA-256) → **2 Convert** (MP3 + FLAC) → **3 Verify integrity** → **4 Delete source** when enabled. `D`/`Unused` files are never deleted unless explicitly marked **Delete**.

### Lookup Tables (Optional)
- **Testimony Table (`namer_testimony_table`, CSV)**: UTF-8 (BOM tolerated) rows `YYYY-MM-DD,Period,Name` where `Period` is `Morning` (<12:00), `Afternoon` (12:00–17:00), or `Evening` (>17:00):
  ```csv
  2026-11-18,Morning,Joe
  2026-11-20,Morning,Josiah
  2026-11-21,Evening,Josephine
  ```
- **Lecture Series Table (`namer_series_table`, TXT)**: Lines matching `<week_number> <Series Title>` (all other lines are ignored):
  ```text
  11 Knowing The Way
  12 Evenings of Time
  ```
- **Series Manager (SQLite, preferred)**: **Manage Series…** in the Inspection Pane stores week-to-series mappings in the `namer_series` table. These override the text table and can cascade a rename across folders, filenames, MP3/FLAC tags, and the index.

### Settings, Expiry & Auto-Open
- Configure folders, tables, regex, thresholds, minimum keep duration (`namer_min_keep_seconds`), source-disconnect behaviour (`namer_close_on_source_disconnect`), and lecture hour slots (`namer_hour_slots` + `namer_hour_tolerance_min`) via **Auto Namer → Auto Namer Settings…** (stored in `settings.json`).
- **Public Testimony Expiry**: On app startup and via **Auto Namer → Expire Public Testimonies Now**, testimonies older than `namer_testimony_public_days` (default `30`) are removed from the public folder only if an identically named copy exists in the archive folder.
- **Drive Insertion Auto-Open**: When `namer_autoopen_on_drive_insert` is enabled, the app polls `namer_source_dir` and opens the Inspection Pane once whenever the folder/drive appears.
- **Background Index Monitor**: Polls the main source folder (default every 30 s) and runs the normal index scan only when size/mtime changes are detected. It pauses during active scans/conversions. Configure it under **Settings** or with `background_index_enabled` and `background_index_interval_seconds`.

Dark mode is optional via the `theme` extra (`pip install chapelsound[theme]`); without it the app keeps a clean native ttk light theme.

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

On Windows, double-click `run_chapelsound.pyw` (or use the installed GUI entry point) to launch without a console window. Diagnostics go to `logs/` and the in-app **Log** pane; the app does not write to a console.

## Running Tests

With `pytest`:
```bash
pytest -v
```

Or using Python's built-in `unittest` (no extra test runner required):
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
