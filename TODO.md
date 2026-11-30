#### TODO ####

## Done

- [x] FLAC master by default, verify MP3 + FLAC integrity before deleting the WAV
- [x] Testimony retention (public folder expires only when an archive copy verifies)
- [x] More than one series per week: manual dropdown plus SQLite Series Manager
- [x] MP3 tags, including co-speaker and derived source fields
- [x] Helper functions for regexing source filenames
- [x] Keyboard shortcuts
- [x] Tooltips, especially for the Auto Namer
- [x] Manual/help page, in-app help, and `docs/USER_MANUAL.md`
- [x] More metadata in the Auto Namer Inspector (date, duration, size, hour, track)
- [x] Size cap for unwanted recordings (< 5 MB auto-marked DELETE)
- [x] Series settings: edit a series and cascade folder/file renames, retag, and index updates
- [x] Close the Auto Namer when the source folder/drive disappears
- [x] More naming edge-case tests
- [x] Suppress the Windows terminal popup (`run_chapelsound.pyw`, no console handler under pythonw)
- [x] Mutagen fields: speaker/co-speaker, term, series, title, track, datetime, language, genre, publisher, comment, transcript, recording year, format, filesize, length
- [x] Eject button for the source drive
- [x] Explicit pipeline: rename → convert → verify → delete
- [x] Three Auto Namer buttons for Recordings, Testimony, and Testimony Archive
- [x] Scrollable main window so controls are never hidden on short screens

## Still open

- [ ] Keep auditing broad exception handling so the indexer and logger never lose state
- [ ] Continue adding naming tests as new recorder filename patterns appear
- [ ] Optional: background drive watcher/indexer (current decision: Auto Namer auto-opens on drive insert only)
- [ ] Optional: packaged Windows build (PyInstaller spec around the console-free `.pyw` launcher)
