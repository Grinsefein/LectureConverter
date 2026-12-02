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

## Open — GUI redesign (separate commit, after the functional fixes)

- [ ] Turn the single long page into tabs/wizard: **Convert**, **Library**, **Log**, **Settings**.
  - [ ] Simple Mode shows only source folder, output folder, Start/Cancel and progress. Move VBR quality, FLAC level, workers, FFmpeg args, `-af` filter and "What do these mean?" into a collapsible **Advanced** panel or Settings dialog.
  - [ ] Replace jargon: "VBR quality (-q:a) 4" → "Quality: Good (recommended)"; "Workers: 2" → "Speed: use 2 CPU cores".
  - [ ] Put one prominent Start button directly under source/output; progress and status directly under it; enable Cancel only while running.
  - [ ] Replace the One file / Multiple / Folder radios and three browse buttons with one **Choose…** button plus drag-and-drop.
  - [ ] Hide options that do not apply: custom pattern fields only when "Custom pattern" is selected; metadata/transcription only when enabled; "Left channel only" and "Force re-convert" only in Advanced.
  - [ ] Make danger obvious: "⚠ Delete original WAV files when done", default unchecked or one-time confirmation; pre-flight summary such as "13 files → 13 MP3 + 13 FLAC. Originals will be deleted."
  - [ ] Friendlier progress: "File 1 of 13 · about 1h 49m left", larger font, "0 done, 0 failed", failures in red with "Show errors", and an "Open output folder" button in the completion dialog.
  - [ ] Clean up the Library table: hide SHA-256 by default; plain-language states instead of ALTERED/PENDING; tooltip or details panel for truncated Notes; empty state "No problems found ✓".
  - [ ] Visual polish: ~10–11 pt base font, 8–12 px group spacing, correct resize weights, one accent colour, tooltips on every setting, sensible minimum window size.
  - [ ] Keep pure `ttk` (no new GUI dependency). Consider an optional light/dark theme later only if it needs no new dependency.
  - [ ] Usability: remember last source folder/settings, plain-name presets (Sermon/speech, Music, Archive only), shortcuts, "Open source folder" button.

## Ideas / backlog

- [ ] Investigate VLM/timetable scanning to extract dates/series without proprietary AI.
- [ ] Optional packaged Windows build (PyInstaller spec around the console-free `.pyw` launcher).
