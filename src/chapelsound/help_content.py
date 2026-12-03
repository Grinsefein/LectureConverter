"""In-app user manual content (single source for the Help viewer and docs)."""

from __future__ import annotations

USER_MANUAL_MARKDOWN = """\
# ChapelSound LectureConverter — User Manual

ChapelSound organises incoming recorder files with the Auto Namer and converts
sermon, lecture, and testimony recordings into small MP3s while keeping a
verified lossless FLAC master. It also indexes every source, detects changes,
and writes ID3 tags.

## Quick start (Recordings)

1. Open the **Recordings** screen (the default home screen in the left
   sidebar). If your recording folders are not yet set, click **Set up
   recording folders…** to choose your source (recorder/SD) folder and
   destination folders.
2. Incoming recordings are scanned automatically when the source appears (when
   auto-scan is enabled) or whenever you click **Rescan** (**F5**).
3. Review the proposed folder paths, types (**L**ecture, **T**estimony,
   **S**unday service, **D**elete/Unused), series, and **Needs edit** flags
   directly in the inline inspection table.
4. Nothing is copied, converted, or deleted until you click **Run Pipeline** (or
   press **Ctrl+Enter**), unless you explicitly opt in to auto-run under
   **Settings → Recording workflow**.
5. Deleting source files is **off by default**. When enabled, a source file is
   removed only after its copy and outputs pass SHA-256 and audio verification.

## Manual conversion

To convert individual files or folders outside the weekly Recordings workflow:

1. Open the **Convert** screen in the left sidebar (or press **Ctrl+Shift+C**,
   or right-click files in **Library** and choose **Convert Selected File(s)**).
2. Click **Choose…** and pick audio files (`.wav` or `.flac`) or a folder.
3. By default, outputs are written next to each source file using standard
   speech MP3 + FLAC archive settings. Turn on **Advanced settings** when you
   need presets, other formats, quality, custom naming patterns, or metadata
   options.
4. Click **Start** (or **Ctrl+Enter**). Progress remains visible in the global
   status bar, and you can switch to another screen while the job runs.

## Navigation and log dock

The left sidebar switches between the five main screens:

- **Recordings** — state-driven home screen with source status, setup card
  (when folders are missing), plan summary, inline inspection table, and
  pipeline controls. Secondary actions (open folders, series manager, audio
  levels, testimony expiry, eject) live under **More ▾**.
- **Convert** — the full converter, now a normal screen instead of a pop-up
  dialog. Choose a file or folder, adjust advanced settings if needed, and
  start the job without leaving the main window.
- **Library** — every file the app has indexed, with plain-text statuses,
  filters, search, and right-click actions. Pages show 25–250 rows at a time
  with a **Showing X–Y of Z** footer. The SHA-256 column is hidden unless you
  enable it in Settings.
- **Tools** — utility cards for **Converter** (opens the Convert screen),
  **Recording settings**, **Series manager**, **Audio content checker**,
  **Metadata & sets**, **Transcription**, **Testimony retention**,
  **Background monitor**, and **Logs and help**.
- **Settings** — Library/appearance options (SHA-256 column, completion pop-up),
  Recording workflow (auto-scan, auto-refresh, opt-in auto-run), Background
  monitor, Safety (delete confirmation, preflight summary), and Logs and help.
  The tab scrolls so nothing is clipped on small screens.

The persistent **Log** is a collapsible bottom dock accessible from any screen
via the **Log** button in the status bar, **View → Toggle Log Dock**, or
**Ctrl+`**. When closed, any new warnings or errors are counted in the status
bar. ChapelSound uses the standard native platform Tkinter appearance with no
third-party themes.

## MP3 + FLAC dual output

The default pipeline produces two files for every source:

| File | Purpose | Typical size |
| --- | --- | --- |
| `.mp3` | Small, portable, tagged copy | 10–30 MB per hour |
| `.flac` | Lossless archive master | 150–400 MB per hour |

* FLAC uses compression level **5** by default (0 = fastest, 12 = smallest).
  Change it under **Advanced settings → Keep lossless FLAC archive** in Manual
  conversion.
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

**Settings → Background monitor** controls **Monitor source folder in
background**, enabled by default with a check every 30 seconds. The same option
is under **Tools**, which also has **Check source folder now**. The monitor
compares source size and modification time against SQLite and runs the normal
index scan only when it finds new, changed, missing, restored, or unhashed
files. It pauses while a scan, conversion, or pipeline job is running and resumes
afterwards. This is portable polling rather than a filesystem event hook, so it
also works on removable drives and network folders.

## Metadata and automatic tagging

Open **Tools → Metadata & sets** (or **Metadata…** in Manual conversion) to edit
ID3 fields: title, speaker, album/series, term, lecture hour, track/disc, genre,
language, comment, cover art, chapters, transcripts, and custom `TXXX` values.

**Auto-fill empty tags from filenames** (enabled by default) derives the title
and recording date from the source filename. Explicit values you type always
win. **Auto-number tracks** assigns sequential numbers when a track number is
empty.

The Recordings pipeline writes a fuller tag set automatically from the planned
row: series/album, speaker (testimonies), lecture hour, track number, genre, and
the recording date. Both the MP3 and FLAC carry the same tags.

Derived source details are stored as separate `TXXX` frames and are never merged
into the artist field: `CO_SPEAKER`, `RECORDING_YEAR`, `SOURCE_FORMAT`,
`SOURCE_FILESIZE`, and `LENGTH` (seconds). The **Co-Speaker** field is editable
on the Metadata **Core** tab.

## Auto Namer & Recordings workflow

The Recordings screen scans your recorder/SD folder, classifies files, proposes
names, and copies them with SHA-256 verification.

### Auto-scan vs auto-run

* **Auto-scan** (on by default): when the source drive appears or the app starts,
  ChapelSound switches to **Recordings** and builds a fresh plan for review.
* **Auto-refresh** (on by default): when new files arrive on a mounted source,
  the plan refreshes after a short pause without stealing focus.
* **Auto-run** (opt-in, off by default): only when explicitly enabled in
  Settings / Recording settings, a clean plan runs automatically. Duplicate
  target names, missing destination folders, or **Needs edit** rows always block
  auto-run.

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
(`namer_edit_queue`), shown in the Recordings inspection table and the Library,
and the row is skipped by the normal pipeline until you clear it. Marking never
joins or cuts audio by itself.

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
inspection table to assign each row manually. The chosen series is used for the
folder name, album tag, and track numbering. No automatic disambiguation is
attempted. For a permanent mapping, open **Manage Series…** and set the series
for that ISO week; SQLite mappings take precedence over the optional text table.

### Regex tester

**Recording Settings…** contains a **Test sample** field. Type a filename and
press **Test Regex** to see the parsed date/time and named groups. The pattern
must contain named groups `(?P<date>\\d{8})` and `(?P<time>\\d{6})`.

### Archive after copy

Enable **After copy: build verified FLAC + MP3** on the Recordings screen to run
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

### Short-recording safety cap

Recordings shorter than **Minimum keep duration** (default 60 seconds) are
automatically marked **DELETE**, whatever their recording type. Files whose
duration cannot be probed are kept. Change or disable the cap under **Recording
Settings…**. Rows marked Delete are removed only after you confirm; unused rows
are remembered in SQLite so they stay unused on later scans.

### Source disconnect and eject

The source watcher monitors your recorder folder while idle. If the drive or
folder disappears, the Recordings screen updates its status and disables or
clears the plan according to **Clear plan when the source folder/drive
disappears**. Use **Eject Source** to unmount the drive safely after copying; it
is disabled while a pipeline job is running.

### Folder shortcuts and row details

**Recordings**, **Testimony**, and **Testimony Archive** buttons open the three
configured output folders directly. Each inspector row also shows its recording
date/time, duration, size, hour, and track number.

### Series Manager

Open **Manage Series…** (on the Recordings screen or under **Tools**) to store
week-to-series mappings in SQLite. The Series Manager can add or update a week,
remove a mapping, or rename a series across matching week/cross-week folders,
audio filenames, MP3/FLAC Album/Series tags, and the SQLite index in one step.
Folder and file renames are optional, and nothing is deleted by the manager.

### Testimony retention

Public testimonies older than **Public testimony days** (default 30) are removed
from the public folder only when a matching archive copy exists. The archive is
checked for the same name and, for WAVs, for the modern verified `.flac` master.
Deleting is previewed first; archive files are never expired.

## Audio Content Checker

Open **Tools → Audio content checker** (**Ctrl+L**), or **Check Audio Levels…**
on the Recordings screen, to see whether a batch of recordings is roughly equally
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
| Ctrl+Enter | Run pipeline (Recordings) or start conversion (Convert) |
| Esc | Close a dialog, or confirm cancelling a running job |
| F1 | Open this manual |
| F5 | Refresh the current screen (rescan source / library) |
| Ctrl+F | Focus the current screen's search or source field |
| Ctrl+A | Select all rows on the current Library page |
| Delete | Remove selected index rows |
| Ctrl+O | Choose source files |
| Ctrl+Shift+O | Choose a source folder |
| Ctrl+Shift+C | Open the Convert screen |
| Ctrl+L | Open the Audio Content Checker |
| Ctrl+, | Open Settings |
| Ctrl+` | Toggle the Log dock |
| Ctrl+1 … Ctrl+5 | Jump to Recordings, Convert, Library, Tools, or Settings |

## Troubleshooting

* **"FLAC archive failed"** — the FLAC did not verify. The WAV is kept; check
  free disk space and the log, then retry.
* **ffmpeg not found** — install ffmpeg or place `ffmpeg(.exe)` in the `bin`
  folder next to the app.
* **Cloud-only files** — files marked as OneDrive/macOS placeholders prompt
  before they are downloaded. Enable **Download OneDrive cloud-only files
  automatically** to skip the prompt in **Manual conversion**.
* **Wrong date parsed** — adjust the Recording Settings regex, or check the
  file's modification time; unmatched names fall back to `mtime`.

## Files and logs

Settings live in the app data folder (`settings.json`), the index in
`lecture_index.sqlite3`, and logs in `logs/`. Use **Open logs folder** in the
Log dock or Tools screen to inspect details of any failure. Diagnostics are
written to the log file and mirrored to the in-app **Log** dock; the app does
not write to a console.

On Windows, launch `run_chapelsound.pyw` (or the installed GUI entry point) to
avoid a console window. `run_chapelsound.py` remains available for terminals and
PyInstaller builds, but it uses the same file/GUI logging.

This manual is also shipped as `docs/USER_MANUAL.md` and can be opened as HTML
via **Help → Open Manual as HTML**, or saved anywhere with **Help → Save Manual
as Markdown…**.
"""
