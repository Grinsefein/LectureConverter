# TODO

Status legend: `[ ]` open · `[~]` in progress · `[x]` done

## GUI redesign — unified Recordings-first app (DONE)

Source plan: `/home/odysseus/.opencode/plan/UNIFIED_GUI_PLAN.md`

### Locked decisions

- [x] Left sidebar navigation: **Recordings · Library · Tools · Settings**, plus a collapsible **Log dock** and a global status bar.
- [x] **Recordings** is the home screen. The Auto Namer inspection table is embedded inline; the separate Auto Namer dialog is no longer the normal workflow.
- [x] **Tools** is the single home for utilities, including **Manual conversion**.
- [x] Manual single-file / multi-file / folder conversion remains fully available, but moves under **Tools** as a dialog.
- [x] Incoming recordings are scanned automatically; the pipeline is **review-first** and auto-run is opt-in.
- [x] **Native Tkinter only**: no third-party GUI libraries, no custom styling. Stock ttk widgets, platform default ttk theme, default fonts and colours.
- [x] Remove `sv-ttk`, the `theme` extra, the theme switcher, `clam` forcing, custom styles, accent/danger/status colours, coloured log/Treeview rows, and styled fonts.
- [x] Log becomes a persistent bottom dock instead of a tab.

### Target layout

```text
┌─────────────────────────────────────────────────────────────────────┐
│ Sidebar                 Content                                     │
│ Recordings   (default)  State-driven recording workspace            │
│ Library                 Index, filters, per-file actions            │
│ Tools                   Utility cards (manual convert, series, etc.)│
│ Settings                App + recording settings                    │
│ Help                    User manual / shortcuts                     │
│ [drive status]                                                      │
├─────────────────────────────────────────────────────────────────────┤
│ Status bar: job state · progress · cancel · source · monitor · log  │
├─────────────────────────────────────────────────────────────────────┤
│ Log dock (collapsible): persistent log, Copy, Clear, Open logs      │
└─────────────────────────────────────────────────────────────────────┘
```

### Screen specifications

#### Recordings (home)

- [ ] Header: title, source status (`Drive ready` / `No source detected` / `Not configured`), last scan time and file count.
- [ ] Setup card when folders are missing: incoming/source, recordings, testimony, testimony archive; link to recording settings.
- [ ] Source card: source path, availability, free space/count, `Rescan`, `Change source…`, `Eject source`, `Open source folder`.
- [ ] “N new files since last plan” indicator from the watcher.
- [ ] Plan summary: Lectures, Sunday services, Testimonies, Unused, Needs edit; total files → outputs.
- [ ] Warning line for duplicate targets, missing destinations, unreadable files.
- [ ] Inline inspection table: Old name | New name | L/T/S/D | Type | Options, with row editing, notes and protected-name behaviour unchanged.
- [ ] Pipeline bar: `Run pipeline`, `Check levels…`, `Manage series…`, `Expire testimonies…`, `Recording settings…`.
- [ ] Persisted pipeline options: build FLAC + MP3 after copy (on), delete sources after copying (off), review before running (on) / auto-run (opt-in).
- [ ] Progress and result area with counts, failures, `Open recordings folder`, `Open archive`, `Show log`.
- [ ] On launch/drive insertion: select Recordings, update status, rescan when `recordings_auto_scan` is on.
- [ ] On new files: debounce-refresh the plan when `recordings_auto_refresh` is on.
- [ ] Auto-run only when `recordings_auto_run` is on and the plan is clean; show a preflight summary.
- [ ] Source disappears idle: show `Source disconnected`, keep/clear the plan according to `namer_close_on_source_disconnect`.
- [ ] Source disappears during a job: cancel safely, report partial results, never delete unverified sources.

#### Library

- [ ] Keep the current table, filters, search and context menu.
- [ ] Remove the primary-header Convert action if it only switches screens.
- [ ] `Convert Selected File(s)…` opens the manual conversion dialog with the selection preloaded.
- [ ] Keep metadata, transcription, rename-MP3, checksum, reveal, copy, mark-pending and remove actions.
- [ ] Remove custom row/status colours; statuses remain explicit words.

#### Tools

- [ ] Card grid, 2 columns wide / 1 column narrow.
- [ ] Manual conversion → `ManualConversionDialog`.
- [ ] Recording settings → `NamerSettingsDialog`.
- [ ] Series Manager → `SeriesManagerDialog`.
- [ ] Audio Content Checker → `LoudnessDialog`.
- [ ] Metadata & Sets → `MetadataEditorDialog`.
- [ ] Transcription → `TranscriptionDialog`.
- [ ] Testimony retention → preview + expire public testimonies with archive copies.
- [ ] Background monitor → on/off and interval.
- [ ] Logs & manual → logs folder, user manual, shortcuts.
- [ ] Cards never launch the old Auto Namer dialog.

#### Settings

- [ ] Appearance: SHA column and completion pop-up only; no theme selector.
- [ ] Recording workflow: folder summary, `Open recording settings…`, auto-scan/auto-refresh/auto-run toggles.
- [ ] Background monitor: keep current controls and interval.
- [ ] Safety: delete confirmation, preflight summary.
- [ ] Remove the old Tools button cluster that duplicates the Tools screen.

#### Log dock

- [ ] Collapsible bottom panel; persist open/closed and height.
- [ ] Copy log, Clear view, Open logs folder.
- [ ] Toggle from status bar, View menu and `Ctrl+``.
- [ ] Uses the existing `log_queue`; no second logger.
- [ ] When closed, status bar shows the last warning/error count or a short line.

#### Status bar

- [ ] Active job label: `Idle` / `Converting 3 of 12` / `Organising recordings 4 of 9` / `Scanning`.
- [ ] Determinate progress for jobs, indeterminate for scans.
- [ ] `Cancel` while a cancellable job runs.
- [ ] Source indicator, background-monitor indicator, ffmpeg warning.
- [ ] Log dock toggle.

### Native-only styling cleanup

- [x] Remove the `theme` optional dependency from `pyproject.toml`.
- [x] Delete `src/chapelsound/gui/theme.py` and every import of it.
- [x] Remove the theme selector, theme hint and `theme` setting from `app.py`, `settings.py`, `log.py`, `library.py` and `config.py`.
- [x] Stop forcing `clam`; leave the platform default ttk theme untouched.
- [x] Remove every `ttk.Style().configure()` / `.map()` call and custom style name:
  - `Accent.TButton`
  - `Danger.TCheckbutton`
  - `Danger.TLabel`
  - `Hint.TLabel`
  - `Progress.TLabel`
  - `Title.TLabel`
  - `Duplicate.TEntry`
  - `Warn.TEntry`
- [x] Remove hardcoded colours everywhere in GUI code:
  - Library row tags/status colours
  - Log text and tag colours
  - Namer banners, details, duplicate rows, warning text
  - Loudness `ok`/`warn` row colours
  - Metadata/transcription/manual hint colours
- [x] Remove appearance-only font overrides; native defaults apply. Keep only stock `TkFixedFont` where useful.
- [x] Remove `root.configure(background=...)` and manual background painting.
- [x] Remove the custom Canvas background colour.
- [x] Plain `ttk.Button` in the primary position; no accent colour.
- [x] Warnings become plain text; duplicates become a warning banner and a plain `(duplicate)` marker.
- [x] Sidebar selection uses stock `ttk.Radiobutton` indicators (or a plain `ttk.Treeview` list), never painted state.
- [x] Add a headless regression test forbidding `sv_ttk`, `theme_use(`, `style.configure(`, `style.map(` and hex colours under `src/chapelsound/gui/`.

### Manual conversion dialog

- [ ] Extract the current Convert UI into `ManualConversionDialog(tk.Toplevel)` in `gui/manual_conversion.py`.
- [ ] Keep source file(s)/folder, output folder, cloud-only handling.
- [ ] Keep Start/Cancel, progress, failures, Show errors, Open output.
- [ ] Keep advanced presets, format, quality, channels, sample rate, workers, force, left-only.
- [ ] Keep FLAC archive, compression, filters and delete-originals.
- [ ] Keep metadata, transcription, naming pattern and preview.
- [ ] Entry points: Tools → Manual conversion; Library context menu with selected files; optional File menu / `Ctrl+Shift+C`.
- [ ] Singleton dialog: raise the existing window instead of opening another.
- [ ] Closing during a job prompts to cancel or keep running; progress remains visible in the status bar.
- [ ] Reuse app-level settings vars so choices persist.

### Shared job coordination

- [ ] Add `gui/jobs.py` with `begin_job`, `update_job`, `finish_job`, `cancel_active_job`, `is_busy`.
- [ ] Kinds: `namer_pipeline`, `manual_conversion`, `scan`, `checksum`, `loudness`.
- [ ] Only one encoding/destructive job at a time.
- [ ] Reject scans during conversions as today.
- [ ] Status bar and active screen subscribe to updates.
- [ ] Adapt existing conversion/namer queues instead of duplicating progress paths.
- [ ] `Ctrl+Enter` runs the current screen’s primary action.

### Code-level refactor

- [ ] `gui/namer_workspace.py`: `NamerWorkspace(ttk.Frame)` containing the inspection UI without window chrome.
- [ ] Workspace API: `rescan()`, `run_pipeline()`, `cancel()`, `is_busy()`, `has_plan()`, `refresh_source_state()`, `shutdown()`.
- [ ] Workspace callbacks: `on_busy_changed`, `on_status`, `on_result`.
- [ ] `gui/namer_settings.py`: move `NamerSettingsDialog` and `_SlotRowWidgets`.
- [ ] `gui/namer_dialog.py`: thin compatibility `NamerInspectionDialog` wrapper.
- [ ] `gui/namer_inspection.py`: compatibility re-export shim.
- [ ] `gui/shell.py`: `SidebarNav`, `StatusBar`, `LogDock`.
- [ ] `gui/screens/recordings.py`: Recordings screen, setup/source/summary/pipeline cards, embedded workspace.
- [ ] `gui/screens/tools.py`: Tools card grid.
- [ ] `gui/recording_watcher.py`: source availability and new-file events; replace `_poll_namer_drive()`.
- [ ] `gui/app.py`: sidebar screen stack, menus, shortcuts, routing, shutdown.
- [ ] Keep `namer/` pure logic, `converter.py`, `scanner.py`, `db.py`, verification and metadata internals unchanged.
- [ ] Remove the Convert tab from navigation after the manual dialog works.
- [ ] Keep the old `NamerInspectionDialog` wrapper for one release, then remove.

### Settings additions / migration

- [ ] `recordings_auto_scan` — `True`
- [ ] `recordings_auto_refresh` — `True`
- [ ] `recordings_auto_run` — `False`
- [ ] `recordings_delete_sources` — `False`
- [ ] `recordings_build_archive` — `True`
- [ ] `log_dock_open` — `False`
- [ ] `log_dock_height` — `160`
- [ ] `nav_section` — `recordings` (replaces `active_tab`)
- [ ] `manual_conversion_geometry` — `""`
- [ ] Keep existing `namer_*` keys; reinterpret `namer_autoopen_on_drive_insert` as select Recordings + auto-scan.
- [ ] Migrate old `active_tab`; keep unknown settings harmless.
- [ ] Keep `advanced_mode` / `advanced_panel_open` for the manual dialog.
- [ ] Persist pipeline checkboxes from the Recordings screen.
- [ ] Remove `theme` from defaults, validation and persistence; old `"theme": "dark"` values are ignored.

### Menus and shortcuts

- [ ] File: Open source/recordings/testimony/archive, Eject source, Open logs, Exit.
- [ ] View: Recordings `Ctrl+1`, Library `Ctrl+2`, Tools `Ctrl+3`, Settings `Ctrl+4`, Toggle log dock `Ctrl+``.
- [ ] Tools: Manual conversion…, Series Manager…, Audio Content Checker… `Ctrl+L`, Metadata & Sets…, Transcription settings…, Expire testimonies…, Recording settings….
- [ ] Help: User manual `F1`, Keyboard shortcuts, Open manual as HTML, Save manual as Markdown.
- [ ] Remove the **Auto Namer** menu cascade.
- [ ] `Ctrl+Enter`: current screen’s primary action.
- [ ] `Ctrl+Shift+C`: manual conversion.
- [ ] Keep `F5`, `Ctrl+F`, `Ctrl+A`, `Delete`, `Ctrl+O` in context.

### Phases

#### Phase 0 — Baseline

- [x] Run the test suite and record a green baseline (`107 tests OK`).
- [ ] Run the app on a desktop and capture the current flow for comparison.
- [ ] Add a manual QA checklist.

#### Phase 0b — Native-only cleanup

- [x] Remove `theme` extra / `sv-ttk`.
- [x] Delete `gui/theme.py` and imports.
- [x] Remove theme UI and setting.
- [x] Remove `clam` forcing, custom styles, colours and fonts.
- [x] Replace duplicate tinting; remove Library/log/loudness colours.
- [x] Add the headless no-custom-styling regression test.
- [x] Verify native look on Linux; document Windows/macOS checks.

#### Phase 1 — Make Auto Namer embeddable

- [x] Create `gui/namer_workspace.py`.
- [x] Create `gui/namer_settings.py`.
- [x] Keep compatibility re-export and thin dialog wrapper (`gui/namer_dialog.py`, `gui/namer_inspection.py`).
- [x] Add lifecycle APIs and callbacks.
- [x] Verify the existing app still works through the wrapper.
- [x] Add import/smoke tests.

#### Phase 2 — App shell

- [x] Add `gui/shell.py` with sidebar, status bar and log dock.
- [x] Replace the notebook with the sidebar screen stack.
- [x] Move Library and Settings into the shell.
- [x] Add Recordings and Tools screens.
- [x] Migrate `active_tab` / `nav_section`; persist log dock state.
- [x] Update shortcuts and `_show_shortcuts`.
- [x] Verify native ttk look and minimum window size.

#### Phase 3 — Recordings screen

- [x] Add `gui/screens/recordings.py`; embed `NamerWorkspace`.
- [x] Add setup/source/summary/pipeline/result cards.
- [x] Persist pipeline options.
- [x] Add `gui/recording_watcher.py`; replace `_poll_namer_drive()`.
- [x] Implement auto-scan, auto-refresh and opt-in auto-run.
- [x] Remove the Auto Namer menu and Convert-tab button.
- [x] Make `_open_namer_inspection()` select Recordings.
- [x] Update shutdown paths.

#### Phase 4 — Tools and manual conversion

- [x] Add `gui/screens/tools.py`.
- [x] Add `gui/manual_conversion.py`; move the Convert UI.
- [x] Remove the Convert tab.
- [x] Wire Library context conversion.
- [x] Add `gui/jobs.py` and route progress.
- [x] Show jobs in the status bar when the dialog is closed.
- [x] Prevent concurrent encoding/destructive jobs.

#### Phase 5 — Settings, docs, tests

- [x] Add/validate new settings and migration.
- [x] Consolidate Settings; add `Open recording settings…`.
- [x] Update menus and shortcuts.
- [x] Rewrite `help_content.py` / `docs/USER_MANUAL.md`.
- [x] Regenerate `docs/user_manual.html`.
- [x] Update `README.md`.
- [x] Add settings/migration tests.
- [x] Update `tests/test_gui_smoke.py`.
- [x] Add `tests/test_no_custom_gui_styling.py`.
- [x] Run `python -m compileall -q run_chapelsound.py src tests` and the full suite.

### Acceptance criteria

- [x] App launches into Recordings, with a setup card when folders are unconfigured.
- [x] Inspection table is inline; no separate Auto Namer window required.
- [x] Tools reachable from the sidebar in one click and from the Tools menu.
- [x] Manual conversion still works for one file, several files and folders, with all existing options.
- [x] Drive insertion scans and prepares a plan by default; it never copies/deletes without a click unless auto-run is explicitly enabled.
- [x] Auto-run refuses duplicate targets or blocking errors and shows the reason.
- [x] Only one encoding/destructive job runs at a time; status bar progress remains visible.
- [x] Log available from every screen through the same persistent logger.
- [x] Only stdlib GUI + native ttk: no `sv-ttk`, no `theme_use("clam")`, no custom styles/colours/fonts.
- [x] Existing tests pass, plus settings/import/no-styling tests.
- [x] Manual and README match the new UI and no longer mention dark mode.

### Risks / mitigations

- [ ] Large `namer_inspection.py` refactor → move mechanically, keep wrapper and re-exports, do not touch `namer/` logic.
- [ ] Conversion methods coupled to app widgets → view/controller boundary or `winfo_exists()` guards; keep app-level settings vars.
- [ ] Overlapping job paths during migration → add coordinator before removing Convert tab; test concurrent-start rejection.
- [ ] Settings migration → keep old keys, map `active_tab`, default new keys safely.
- [ ] Headless CI cannot test layout → import/AST/settings tests and manual checklist.
- [ ] Removing colour-coded statuses reduces glanceability → explicit words and plain-text counts.
- [ ] Native ttk differs per OS → test Linux, document Windows/macOS checks.

### Deferred / optional

- [ ] True tray/watch mode that auto-runs on new files.
- [ ] First-run folder setup wizard.
- [ ] Drag-and-drop onto Recordings/Tools.
- [ ] Per-file “convert only this row” action in the plan table.
- [ ] Replace the custom table with `ttk.Treeview` for accessibility/performance.
- [ ] Merge Library and Recordings indexes into one unified recording record.
- [ ] PyInstaller packaging after the UI settles.

---

## Done — earlier work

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

## Done — earlier GUI redesign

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
  - [x] Optional light/dark theme via the `theme` extra (`sv-ttk`), with native-ttk fallback. **Reversed by the native-only decision above.**
  - [x] Remember last source folder/settings, plain-name presets (Sermon/speech, Music, Archive only), shortcuts, and an **Open source folder** button.

## Ideas / backlog

- [ ] Investigate VLM/timetable scanning to extract dates/series without proprietary AI.
- [ ] Optional packaged Windows build (PyInstaller spec around the console-free `.pyw` launcher).
