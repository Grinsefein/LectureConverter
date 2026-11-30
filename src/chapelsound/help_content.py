"""In-app user manual content (single source for the Help viewer and docs)."""

from __future__ import annotations

USER_MANUAL_MARKDOWN = """\
# ChapelSound LectureConverter — User Manual

ChapelSound converts sermon, lecture, and testimony recordings into small MP3s
while keeping a verified lossless FLAC master. It also indexes every source,
detects changes, writes ID3 tags, and can organise incoming recorder files with
the Auto Namer.

## Quick start

1. Choose **One audio file**, **Multiple audio files**, or **All audio files in a
   folder**. Sources may be `.wav` or `.flac`; existing FLAC sources are already
   the lossless master and only need the MP3 companion.
2. Pick the source and (optionally) an output folder. By default the MP3 and
   FLAC are written next to each source file.
3. Select a preset and click **Start** (or press **Ctrl+Enter**).
4. Wait for the status column to show **converted**. If the checkbox
   **Delete source WAV after both outputs verify** is on, the WAV is removed
   only after the MP3 and FLAC checks pass.

## MP3 + FLAC dual output

The default pipeline produces two files for every source:

| File | Purpose | Typical size |
| --- | --- | --- |
| `.mp3` | Small, portable, tagged copy | 10–30 MB per hour |
| `.flac` | Lossless archive master | 150–400 MB per hour |

* FLAC uses compression level **5** by default (0 = fastest, 12 = smallest).
  Change it under **Advanced → Keep lossless FLAC archive**.
* The FLAC archive is a raw source master: speech filters are **not** applied
  unless you enable **Apply speech filters to FLAC too**.
* Source WAVs are never deleted until:
  1. the lossless FLAC decodes to exactly the same PCM samples (SHA-256), and
  2. the MP3 still matches duration, loudness, peak level, and envelope.
* If either check fails, the WAV, MP3, and a diagnostic message are kept so you
  can retry safely.
* When a WAV is removed, the index re-keys the record to the FLAC file, so the
  FLAC becomes the primary source for future scans, previews, and re-conversion.

## Index and integrity

The SQLite index stores the source path, size, modification time, SHA-256, and
the MP3/FLAC companion paths. A scan reports:

* **converted** — output exists and matches the index;
* **pending** — no output yet;
* **altered** — the source checksum changed after conversion;
* **missing** — the source disappeared;
* **renamed** — the MP3 was renamed but still matches the indexed checksum.

Use the toolbar filters and search box to find rows. **F5** rescans; **Ctrl+F**
focuses search; **Delete** removes the selected index rows (not files).

## Metadata and automatic tagging

Open **Metadata…** to edit ID3 fields: title, speaker, album/series, term,
lecture hour, track/disc, genre, language, comment, cover art, chapters,
transcripts, and custom `TXXX` values.

**Auto-fill empty tags from filenames** (enabled by default) derives the title
and recording date from the source filename. Explicit values you type always
win. **Auto-number tracks** assigns sequential numbers when a track number is
empty.

The Auto Namer writes a fuller tag set automatically from the planned row:
series/album, speaker (testimonies), lecture hour, track number, genre, and the
recording date. Both the MP3 and FLAC carry the same tags.

## Auto Namer

The Auto Namer scans a recorder/SD folder, classifies files, proposes names, and
copies them with SHA-256 verification.

### Classification

* **D / Unused** — filename does not match the recording regex, or the file was
  previously marked unused.
* **T / Testimony** — shorter than the testimony threshold (default 15 min).
* **S / Sunday Service** — recorded on a Sunday.
* **L / Lecture** — everything else.

### Naming

* Lecture: `w{WW} {Series}/{Mmm}{DD}_hour{H}_{SeriesCamel}_{NN}.wav`
* Sunday Service: `!SundayServices/{Mmm}{DD}_SundayServices.wav`
* Testimony: `{Mmm}{DD}_Testimony_{Name}.wav`

Existing files are never overwritten: collisions get ` (2)`, ` (3)`, and so on.
Sources are deleted only after the copy is verified, and only when deletion is
enabled.

### Multiple series in one week

If more than one lecture series occurs in the same week, the planner cannot
guess which file belongs to which series. Use the **Series** dropdown in the
Inspection Pane to assign each row manually. The chosen series is used for the
folder name, album tag, and track numbering. No automatic disambiguation is
attempted.

### Regex tester

**Auto Namer → Auto Namer Settings…** contains a **Test sample** field. Type a
filename and press **Test Regex** to see the parsed date/time and named groups.
The pattern must contain named groups `(?P<date>\\d{8})` and
`(?P<time>\\d{6})`.

### Archive after copy

Enable **After copy: build verified FLAC + MP3** in the Inspection Pane to run
the same dual-output pipeline on each copied WAV. The copied WAV is removed only
when both outputs verify, so archive folders end up with FLAC + MP3 instead of
large WAVs.

### Testimony retention

Public testimonies older than **Public testimony days** (default 30) are removed
from the public folder only when a matching archive copy exists. The archive is
checked for the same name and, for WAVs, for the modern verified `.flac` master.
Deleting is previewed first; archive files are never expired.

## Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| Ctrl+Enter | Start conversion |
| Esc | Cancel the running job / close dialog |
| F1 | Open this manual |
| F5 | Rescan the source folder |
| Ctrl+F | Focus the search box |
| Ctrl+A | Select all index rows |
| Delete | Remove selected index rows |
| Ctrl+O | Choose source files |
| Ctrl+Shift+O | Choose a source folder |
| Ctrl+, | Open settings |

## Troubleshooting

* **"FLAC archive failed"** — the FLAC did not verify. The WAV is kept; check
  free disk space and the log, then retry.
* **ffmpeg not found** — install ffmpeg or place `ffmpeg(.exe)` in the `bin`
  folder next to the app.
* **Cloud-only files** — files marked as OneDrive/macOS placeholders are skipped
  unless **Allow cloud download** is enabled.
* **Wrong date parsed** — adjust the Auto Namer regex, or check the file's
  modification time; unmatched names fall back to `mtime`.

## Files and logs

Settings live in the app data folder (`settings.json`), the index in
`lecture_index.sqlite3`, and logs in `logs/`. Use **Open log folder** in the app
to inspect details of any failure.

This manual is also shipped as `docs/USER_MANUAL.md` and can be opened as HTML
via **Help → Open Manual as HTML**, or saved anywhere with **Help → Save Manual
as Markdown…**.
"""
