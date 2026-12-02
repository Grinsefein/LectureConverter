"""In-app user manual content (single source for the Help viewer and docs)."""

from __future__ import annotations

USER_MANUAL_MARKDOWN = """\
# ChapelSound LectureConverter — User Manual

ChapelSound converts sermon, lecture, and testimony recordings into small MP3s
while keeping a verified lossless FLAC master. It also indexes every source,
detects changes, writes ID3 tags, and can organise incoming recorder files with
the Auto Namer.

## Quick start

1. On the **Convert** tab, click **Choose…** and pick audio files or a folder.
   Sources may be `.wav` or `.flac`; existing FLAC sources are already the
   lossless master and only need the MP3 companion.
2. Pick an output folder if you want one. By default the MP3 and FLAC are
   written next to each source file.
3. Simple Mode uses a standard speech MP3. Turn on **Advanced settings** when
   you need presets, other formats, quality, FLAC options or naming patterns.
4. Click **Start** (or press **Ctrl+Enter**). Progress appears directly below
   the button, and failures are shown in red with **Show errors**.
5. Deleting originals is **off by default**. If you enable
   **⚠ Delete original WAV files when done**, the app asks once before the run
   and removes a WAV only after the outputs verify.

## The four tabs

- **Convert** — source, output, Start/Cancel, friendly progress and an optional
  **Advanced settings** panel for presets, format, quality, speed, archiving,
  metadata and naming.
- **Library** — every file the app has indexed, with plain-language statuses,
  filters, search and right-click actions. The SHA-256 column is hidden unless
  you enable it in Settings.
- **Log** — the persistent application log, with Copy log, Clear view and a
  shortcut to the logs folder.
- **Settings** — theme, SHA-256 column, completion pop-up, delete confirmation,
  the pre-flight summary, and the background monitor.

Dark mode is optional: install the `theme` extra (`pip install
chapelsound[theme]`) and choose **Dark** under **Settings → Appearance**.

## MP3 + FLAC dual output

The default pipeline produces two files for every source:

| File | Purpose | Typical size |
| --- | --- | --- |
| `.mp3` | Small, portable, tagged copy | 10–30 MB per hour |
| `.flac` | Lossless archive master | 150–400 MB per hour |

* FLAC uses compression level **5** by default (0 = fastest, 12 = smallest).
  Change it under **Advanced settings → Keep lossless FLAC archive**.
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

* **Done** — output exists and matches the index;
* **Waiting** — no output yet;
* **Needs re-check** — the source checksum changed after conversion;
* **Missing** — the source disappeared;
* **Renamed** — the MP3 was renamed but still matches the indexed checksum.

Use the toolbar filters and search box to find rows. **F5** rescans; **Ctrl+F**
focuses search; **Delete** removes the selected index rows (not files).

### Background index monitor

Advanced mode has **Monitor source folder in background**, enabled by default
with a check every 30 seconds. The same switch is under **Tools**, which also has
**Check source folder now**. The monitor compares source size and modification
time against SQLite and runs the normal index scan only when it finds new,
changed, missing, restored, or unhashed files. It pauses while a scan or
conversion is running and resumes afterwards. This is portable polling rather
than a filesystem event hook, so it also works on removable drives and network
folders.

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

Derived source details are stored as separate `TXXX` frames and are never merged
into the artist field: `CO_SPEAKER`, `RECORDING_YEAR`, `SOURCE_FORMAT`,
`SOURCE_FILESIZE`, and `LENGTH` (seconds). The **Co-Speaker** field is editable
on the Metadata **Core** tab.

## Auto Namer

The Auto Namer scans a recorder/SD folder, classifies files, proposes names, and
copies them with SHA-256 verification.

### Classification

* **D / Unused** — filename does not match the recording regex, the file was
  previously marked unused, or it is shorter than **Minimum keep duration**
  (default 60 seconds; see the safety cap below).
* **T / Testimony** — shorter than the testimony threshold (default 15 min).
* **S / Sunday Service** — recorded on a Sunday.
* **L / Lecture** — everything else.

### Needs editing

Tick **Needs edit** on a row when the recording must be repaired manually, for
example when the recorder stopped mid-lecture and started a second file. Add an
optional note such as “join with the next file”. The mark is stored in SQLite
(`namer_edit_queue`), shown in the Inspection Pane and the Library, and the row
is skipped by the normal pipeline until you clear it. Marking never joins or
cuts audio by itself.

### Naming

* Lecture: `w{WW} {Series}/{Mmm}{DD}_hour{H}_{SeriesCamel}_{NN}.wav`
* Sunday Service: `!SundayServices/{Mmm}{DD}_SundayServices.wav`
* Testimony: `{Mmm}{DD}_Testimony_{Name}.wav`

Existing files are never overwritten: collisions get ` (2)`, ` (3)`, and so on.
Sources are deleted only after the copy is verified, and only when deletion is
enabled.

Changing the `_{NN}` lecture number in a proposed filename updates that row's
track tag and renumbers the later lectures in the same folder, so the batch
stays sequential. Changing the description updates the title tag as well.
Protected date, week, and hour parts still revert to the generated values.

### Multiple series in one week

If more than one lecture series occurs in the same week, the planner cannot
guess which file belongs to which series. Use the **Series** dropdown in the
Inspection Pane to assign each row manually. The chosen series is used for the
folder name, album tag, and track numbering. No automatic disambiguation is
attempted. For a permanent mapping, open **Manage Series…** and set the series
for that ISO week; SQLite mappings take precedence over the optional text table.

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

### Pipeline stages

Every confirmed row runs the same explicit pipeline:

1. **Rename** — copy the source to its planned destination and verify the copy
   with SHA-256.
2. **Convert** — build the MP3 and verified FLAC master when archive-after-copy
   is enabled.
3. **Verify integrity** — confirm the lossless master and lossy companion.
4. **Delete source** — remove the original only when deletion is enabled and
   every verification passed.

The progress line shows the current stage, and the confirmation dialog repeats
the order before anything is changed.

### Short-recording safety cap

Recordings shorter than **Minimum keep duration** (default 60 seconds) are
automatically marked **DELETE**, whatever their recording type. Files whose
duration cannot be probed are kept. Change or disable the cap under **Auto Namer
Settings…**. Rows marked Delete are removed only after you confirm; unused rows
are remembered in SQLite so they stay unused on later scans.

### Source disconnect and eject

The Inspection Pane checks the source every few seconds. If the drive or folder
disappears, it warns and closes (configurable under Auto Namer Settings…). Use
**Eject Source** to unmount the drive safely after copying; it is disabled while
a copy/convert operation is running.

### Folder shortcuts and row details

**Recordings**, **Testimony**, and **Testimony Archive** buttons open the three
configured output folders directly. Each inspector row also shows its recording
date/time, duration, size, hour, and track number.

### Series Manager

Open **Manage Series…** in the Inspection Pane to store week-to-series mappings
in SQLite. The Series Manager can add or update a week, remove a mapping, or
rename a series across matching week/cross-week folders, audio filenames,
MP3/FLAC Album/Series tags, and the SQLite index in one step. Folder and file
renames are optional, and nothing is deleted by the manager.

### Testimony retention

Public testimonies older than **Public testimony days** (default 30) are removed
from the public folder only when a matching archive copy exists. The archive is
checked for the same name and, for WAVs, for the modern verified `.flac` master.
Deleting is previewed first; archive files are never expired.

## Audio Content Checker

Open **Tools → Audio Content Checker…** (Ctrl+L), or **Check Audio Levels…** in
the Auto Namer toolbar, to see whether a batch of recordings is roughly equally
loud before you publish it.

* The checker runs ffmpeg's `loudnorm` filter in measurement-only mode and
  reports integrated loudness (**LUFS**), **true peak** (dBTP), and loudness
  range (LRA). It never changes the audio.
* Set a **target** (default −16 LUFS, suitable for speech) and a **tolerance**
  (default ±3 LU). Files outside that window are flagged as too quiet or too
  loud; peaks above the limit (default −1 dBTP) are flagged as possible clipping.
* The footer shows the measured count, flagged count, and the loudness spread
  across the batch. A batch is called consistent when no file is flagged and
  the spread stays within twice the tolerance.
* **Add Files…** and **Add Folder…** extend the list; **Copy Report** puts a
  plain-text summary on the clipboard. Selected index rows (or the current
  source folder) are pre-loaded when the dialog opens.
* If outliers are found, convert those files with a loudnorm-based preset (for
  example **Speech Cleanup**) before copying them to the public folder.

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
| Ctrl+L | Open the Audio Content Checker |
| Ctrl+, | Open Settings |
| Ctrl+1 … Ctrl+4 | Jump to Convert, Library, Log or Settings |

## Troubleshooting

* **"FLAC archive failed"** — the FLAC did not verify. The WAV is kept; check
  free disk space and the log, then retry.
* **ffmpeg not found** — install ffmpeg or place `ffmpeg(.exe)` in the `bin`
  folder next to the app.
* **Cloud-only files** — files marked as OneDrive/macOS placeholders prompt
  before they are downloaded. Enable **Download OneDrive cloud-only files
  automatically** to skip the prompt. The switch is on the Convert tab in both
  Simple and Advanced settings.
* **Wrong date parsed** — adjust the Auto Namer regex, or check the file's
  modification time; unmatched names fall back to `mtime`.

## Files and logs

Settings live in the app data folder (`settings.json`), the index in
`lecture_index.sqlite3`, and logs in `logs/`. Use **Open log folder** in the app
to inspect details of any failure. Diagnostics are written to the log file and
mirrored to the in-app **Log** pane; the app does not write to a console.

On Windows, launch `run_chapelsound.pyw` (or the installed GUI entry point) to
avoid a console window. `run_chapelsound.py` remains available for terminals and
PyInstaller builds, but it uses the same file/GUI logging. If the main window is
shorter than its content, a scrollbar appears so no control is hidden off-screen.

This manual is also shipped as `docs/USER_MANUAL.md` and can be opened as HTML
via **Help → Open Manual as HTML**, or saved anywhere with **Help → Save Manual
as Markdown…**.
"""
