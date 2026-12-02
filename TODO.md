# TODO

## Done

- [x] FLAC master by default, verify MP3 + FLAC integrity before deleting the WAV
- [x] Testimony retention (public folder expires only when an archive copy verifies)
- [x] More than one series per week: manual dropdown plus SQLite Series Manager
- [x] MP3 tags, including co-speaker and derived source fields
- [x] Helper functions for regexing source filenames
- [x] Keyboard shortcuts
- [x] Tooltips, especially for the Auto Namer
- [x] Manual/help page, in-app help, and `docs/USER_MANUAL.md`
- [x] Audio Content Checker: ffmpeg loudnorm LUFS/true-peak/LRA measurement with batch consistency warnings
- [x] More metadata in the Auto Namer Inspector (date, duration, size, hour, track)
- [x] Size cap for unwanted recordings (< 5 MB auto-marked DELETE) — superseded by the duration rule below
- [x] Series settings: edit a series and cascade folder/file renames, retag, and index updates
- [x] Close the Auto Namer when the source folder/drive disappears
- [x] More naming edge-case tests
- [x] Suppress the Windows terminal popup (`run_chapelsound.pyw`, no console handler under pythonw)
- [x] Log only to the rotating file log and the in-app Log pane; no stderr/console handler, and Tk callback errors go to the log
- [x] Mutagen fields: speaker/co-speaker, term, series, title, track, datetime, language, genre, publisher, comment, transcript, recording year, format, filesize, length
- [x] Eject button for the source drive
- [x] Explicit pipeline: rename → convert → verify → delete
- [x] Three Auto Namer buttons for Recordings, Testimony, and Testimony Archive
- [x] Scrollable main window so controls are never hidden on short screens
- [x] Always-on background drive/index monitor with change detection and pause during active jobs

## Open — functional

- [x] Replace the < 5 MB DELETE cap with a **< 1 minute** duration rule, because some short test recordings are under a minute.
  - Default threshold: 60 seconds, configurable (in seconds) under Auto Namer Settings.
  - Applies to **all recording types** (sub-minute files are classified as testimonies, so L/S-only would never fire).
  - Keep the file when the duration cannot be probed (do not guess from size).
- [x] Allow marking a file as **"Needs editing"** (e.g. the recorder stopped mid-lecture and a new file was started).
  - Mark/queue only for now — no automatic join or cut in this step.
  - Shown with an optional per-file note in the Auto Namer and Library; stored in SQLite (`namer_edit_queue`).
  - Marked files are skipped by the normal pipeline until the flag is cleared.
- [x] Add more **inline/hover tooltips** throughout the app (every setting, button, status and table column), not only the pop-up Markdown help.
- [x] Show **"Download OneDrive cloud-only"** in Simple Mode and honour the checkbox in both modes.
- [x] Dynamic name edits: when the user changes the lecture/series number in a planned Auto Namer filename, apply it to the embedded tags and renumber the following lectures in the batch.
- [ ] Keep auditing broad exception handling so the indexer and logger never lose state.
- [ ] Continue adding naming tests as new recorder filename patterns appear.

## Done — GUI redesign

- [x] Turn the single long page into tabs: **Convert**, **Library**, **Log**, **Settings**.
  - [x] Simple Mode shows source, output, Start/Cancel and progress. VBR quality, FLAC level, workers, FFmpeg args, `-af` filter and "What do these mean?" live under a collapsible **Advanced settings** panel.
  - [x] Replace jargon: "VBR quality (-q:a) 4" → "Good (recommended) (4)"; "Workers: 2" → "CPU cores to use: 2".
  - [x] One prominent Start button directly under source/output; progress and status directly under it; Cancel enabled only while running.
  - [x] Replace the One file / Multiple / Folder radios and three browse buttons with one **Choose…** menu (drag-and-drop deferred).
  - [x] Hide options that do not apply: custom naming fields only in Advanced; metadata/transcription details only when enabled.
  - [x] Make danger obvious: "⚠ Delete original WAV files when done", default unchecked, one-time confirmation, and a pre-flight summary such as "13 files → 13 MP3 + 13 FLAC. Originals will be kept."
  - [x] Friendlier progress: "File 1 of 13 — path", larger line, "0 done, 0 failed", failures in red with **Show errors**, and **Open output folder** in the completion dialog.
  - [x] Clean up the Library table: hide SHA-256 by default; plain-language statuses; tooltips for truncated Notes; friendly column names.
  - [x] Visual polish: 11 pt base font, tab spacing, one accent colour, tooltips, sensible minimum window size.
  - [x] Optional light/dark theme via the `theme` extra (`sv-ttk`), with native-ttk fallback.
  - [x] Remember last source folder/settings, plain-name presets (Sermon/speech, Music, Archive only), shortcuts, and an **Open source folder** button.

## Ideas / backlog

- [ ] Investigate VLM/timetable scanning to extract dates/series without proprietary AI.
- [ ] Optional packaged Windows build (PyInstaller spec around the console-free `.pyw` launcher).
