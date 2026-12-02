"""Thread-safe SQLite index for lectures, checksums, and reusable Album Sets."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sqlite3
import threading

from chapelsound.models import AlbumSet, NamerSeries


class LectureIndexDB:
    """Thread-safe SQLite persistence layer for WAV/MP3 state and Album Sets."""

    EXPECTED_COLUMNS: dict[str, str] = {
        "wav_path": "TEXT PRIMARY KEY",
        "rel_key": "TEXT NOT NULL",
        "mp3_path": "TEXT NOT NULL",
        "wav_size": "INTEGER NOT NULL DEFAULT 0",
        "wav_mtime_ns": "INTEGER NOT NULL DEFAULT 0",
        "wav_checksum": "TEXT NOT NULL DEFAULT ''",
        "mp3_size": "INTEGER",
        "mp3_checksum": "TEXT NOT NULL DEFAULT ''",
        "encode_profile": "TEXT NOT NULL DEFAULT ''",
        "preset_name": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'pending'",
        "availability": "TEXT NOT NULL DEFAULT 'local'",
        "file_state": "TEXT NOT NULL DEFAULT 'new'",
        "previous_wav_path": "TEXT NOT NULL DEFAULT ''",
        "old_mp3_path": "TEXT NOT NULL DEFAULT ''",
        "flac_path": "TEXT NOT NULL DEFAULT ''",
        "flac_size": "INTEGER",
        "flac_checksum": "TEXT NOT NULL DEFAULT ''",
        "source_kind": "TEXT NOT NULL DEFAULT 'wav'",
        "archive_state": "TEXT NOT NULL DEFAULT ''",
        "archive_verified_at": "TEXT NOT NULL DEFAULT ''",
        "set_id": "TEXT NOT NULL DEFAULT ''",
        "meta_summary": "TEXT NOT NULL DEFAULT ''",
        "notes": "TEXT NOT NULL DEFAULT ''",
        "last_error": "TEXT",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    }

    def __init__(
        self,
        db_path: Path,
        logger: logging.Logger,
        journal_mode: str = "WAL",
    ) -> None:
        self.db_path = db_path
        self.logger = logger
        self.journal_mode = journal_mode if journal_mode in ("WAL", "DELETE") else "WAL"
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, contextlib.closing(self._connect()) as conn:
            conn.execute(f"PRAGMA journal_mode={self.journal_mode};")
            conn.execute("PRAGMA synchronous=NORMAL;")

            with conn:
                table_exists = (
                    conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='lectures'"
                    ).fetchone()
                    is not None
                )

                if table_exists:
                    info = conn.execute("PRAGMA table_info(lectures)").fetchall()
                    cols = {row["name"] for row in info}
                    pk_cols = {row["name"] for row in info if row["pk"] > 0}

                    if pk_cols != {"wav_path"}:
                        if "wav_path" in cols and ("rel_key" in cols or "rel_path" in cols):
                            self.logger.info(
                                "Migrating SQLite lectures table to wav_path primary key..."
                            )
                            rel_expr = (
                                "rel_key"
                                if "rel_key" in cols
                                else "REPLACE(rel_path, '\\', '/')"
                            )
                            profile_expr = (
                                "COALESCE(encode_profile, '')"
                                if "encode_profile" in cols
                                else "''"
                            )
                            conn.execute("ALTER TABLE lectures RENAME TO lectures_legacy")
                            self._create_lectures_table(conn)
                            conn.execute(
                                f"""
                                INSERT OR REPLACE INTO lectures (
                                    wav_path, rel_key, mp3_path, wav_size, wav_mtime_ns,
                                    mp3_size, encode_profile, status, last_error, updated_at
                                )
                                SELECT
                                    wav_path, {rel_expr}, mp3_path, wav_size, wav_mtime_ns,
                                    mp3_size, {profile_expr}, status, last_error, updated_at
                                FROM lectures_legacy
                                """
                            )
                            conn.execute("DROP TABLE lectures_legacy")
                        else:
                            self.logger.warning(
                                "Recreating incompatible SQLite lectures table schema."
                            )
                            conn.execute("DROP TABLE lectures")
                            table_exists = False
                    else:
                        for col_name, col_def in self.EXPECTED_COLUMNS.items():
                            if col_name not in cols and col_name != "wav_path":
                                self.logger.info(
                                    "Adding column %s to SQLite lectures table...",
                                    col_name,
                                )
                                conn.execute(
                                    f"ALTER TABLE lectures ADD COLUMN {col_name} {col_def}"
                                )

                if not table_exists:
                    self._create_lectures_table(conn)

                self._create_album_sets_table(conn)
                self._create_namer_unused_table(conn)
                self._create_namer_edit_table(conn)
                self._create_namer_series_table(conn)

                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_lectures_rel_key ON lectures(rel_key)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_lectures_wav_checksum ON lectures(wav_checksum)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_lectures_status ON lectures(status)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_lectures_mp3_path ON lectures(mp3_path)"
                )

        self.logger.debug("Initialized SQLite index at %s", self.db_path)

    @staticmethod
    def _create_lectures_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE lectures (
                wav_path TEXT PRIMARY KEY,
                rel_key TEXT NOT NULL,
                mp3_path TEXT NOT NULL,
                wav_size INTEGER NOT NULL DEFAULT 0,
                wav_mtime_ns INTEGER NOT NULL DEFAULT 0,
                wav_checksum TEXT NOT NULL DEFAULT '',
                mp3_size INTEGER,
                mp3_checksum TEXT NOT NULL DEFAULT '',
                encode_profile TEXT NOT NULL DEFAULT '',
                preset_name TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                availability TEXT NOT NULL DEFAULT 'local',
                file_state TEXT NOT NULL DEFAULT 'new',
                previous_wav_path TEXT NOT NULL DEFAULT '',
                old_mp3_path TEXT NOT NULL DEFAULT '',
                flac_path TEXT NOT NULL DEFAULT '',
                flac_size INTEGER,
                flac_checksum TEXT NOT NULL DEFAULT '',
                source_kind TEXT NOT NULL DEFAULT 'wav',
                archive_state TEXT NOT NULL DEFAULT '',
                archive_verified_at TEXT NOT NULL DEFAULT '',
                set_id TEXT NOT NULL DEFAULT '',
                meta_summary TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                last_error TEXT,
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """
        )

    @staticmethod
    def _create_album_sets_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS album_sets (
                set_id TEXT PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                series TEXT NOT NULL DEFAULT '',
                term TEXT NOT NULL DEFAULT '',
                mirror_term_to_group INTEGER NOT NULL DEFAULT 1,
                album_artist TEXT NOT NULL DEFAULT '',
                default_speaker TEXT NOT NULL DEFAULT '',
                default_datetime TEXT NOT NULL DEFAULT '',
                default_genre TEXT NOT NULL DEFAULT 'Lecture',
                publisher TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT '',
                cover_art_path TEXT NOT NULL DEFAULT '',
                default_comment TEXT NOT NULL DEFAULT '',
                podcast_mode INTEGER NOT NULL DEFAULT 0,
                custom_tags_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """
        )

    @staticmethod
    def _create_namer_unused_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS namer_unused (
                source_key TEXT PRIMARY KEY,
                marked_at TEXT NOT NULL DEFAULT ''
            )
            """
        )

    @staticmethod
    def _create_namer_edit_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS namer_edit_queue (
                source_key TEXT PRIMARY KEY,
                source_path TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                marked_at TEXT NOT NULL DEFAULT ''
            )
            """
        )

    @staticmethod
    def _create_namer_series_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS namer_series (
                series_id TEXT PRIMARY KEY,
                week_number INTEGER UNIQUE NOT NULL,
                name TEXT NOT NULL,
                term TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """
        )

    @staticmethod
    def now_iso() -> str:
        return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, object]:
        return dict(row)

    @classmethod
    def _normalize_record_tuple(
        cls, r: dict[str, object], fallback_iso: str
    ) -> tuple[object, ...]:
        return (
            str(r["wav_path"]),
            str(r["rel_key"]),
            str(r["mp3_path"]),
            int(r.get("wav_size") or 0),
            int(r.get("wav_mtime_ns") or 0),
            str(r.get("wav_checksum") or ""),
            int(r["mp3_size"]) if r.get("mp3_size") is not None else None,
            str(r.get("mp3_checksum") or ""),
            str(r.get("encode_profile") or ""),
            str(r.get("preset_name") or ""),
            str(r.get("status") or "pending"),
            str(r.get("availability") or "local"),
            str(r.get("file_state") or "new"),
            str(r.get("previous_wav_path") or ""),
            str(r.get("old_mp3_path") or ""),
            str(r.get("flac_path") or ""),
            int(r["flac_size"]) if r.get("flac_size") is not None else None,
            str(r.get("flac_checksum") or ""),
            str(r.get("source_kind") or ("flac" if str(r["wav_path"]).lower().endswith(".flac") else "wav")),
            str(r.get("archive_state") or ""),
            str(r.get("archive_verified_at") or ""),
            str(r.get("set_id") or ""),
            str(r.get("meta_summary") or ""),
            str(r.get("notes") or ""),
            r.get("last_error"),
            str(r.get("updated_at") or fallback_iso),
        )

    _UPSERT_SQL = """
        INSERT INTO lectures (
            wav_path, rel_key, mp3_path, wav_size, wav_mtime_ns, wav_checksum,
            mp3_size, mp3_checksum, encode_profile, preset_name, status,
            availability, file_state, previous_wav_path, old_mp3_path,
            flac_path, flac_size, flac_checksum, source_kind, archive_state,
            archive_verified_at, set_id, meta_summary, notes, last_error, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(wav_path) DO UPDATE SET
            rel_key = excluded.rel_key,
            mp3_path = excluded.mp3_path,
            wav_size = excluded.wav_size,
            wav_mtime_ns = excluded.wav_mtime_ns,
            wav_checksum = excluded.wav_checksum,
            mp3_size = excluded.mp3_size,
            mp3_checksum = excluded.mp3_checksum,
            encode_profile = excluded.encode_profile,
            preset_name = excluded.preset_name,
            status = excluded.status,
            availability = excluded.availability,
            file_state = excluded.file_state,
            previous_wav_path = excluded.previous_wav_path,
            old_mp3_path = excluded.old_mp3_path,
            flac_path = excluded.flac_path,
            flac_size = excluded.flac_size,
            flac_checksum = excluded.flac_checksum,
            source_kind = excluded.source_kind,
            archive_state = excluded.archive_state,
            archive_verified_at = excluded.archive_verified_at,
            set_id = excluded.set_id,
            meta_summary = excluded.meta_summary,
            notes = excluded.notes,
            last_error = excluded.last_error,
            updated_at = excluded.updated_at
    """

    def upsert_record(self, record: dict[str, object]) -> dict[str, object]:
        now = self.now_iso()
        stored = dict(record)
        stored.setdefault("updated_at", now)
        if not stored["updated_at"]:
            stored["updated_at"] = now
        row_tuple = self._normalize_record_tuple(stored, now)
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(self._UPSERT_SQL, row_tuple)
        return stored

    def batch_upsert(self, records: list[dict[str, object]]) -> None:
        if not records:
            return
        now = self.now_iso()
        rows = [self._normalize_record_tuple(r, now) for r in records]
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.executemany(self._UPSERT_SQL, rows)

    def delete_records(self, wav_paths: list[str]) -> int:
        if not wav_paths:
            return 0
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.executemany(
                    "DELETE FROM lectures WHERE wav_path = ?",
                    [(p,) for p in wav_paths],
                )
        return len(wav_paths)

    def rekey_record(self, old_path: str, record: dict[str, object]) -> dict[str, object]:
        """Replace the primary source key, e.g. WAV -> FLAC after archiving."""
        now = self.now_iso()
        stored = dict(record)
        stored.setdefault("updated_at", now)
        if not stored["updated_at"]:
            stored["updated_at"] = now
        row_tuple = self._normalize_record_tuple(stored, now)
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM lectures WHERE wav_path = ?", (old_path,))
                conn.execute(self._UPSERT_SQL, row_tuple)
        return stored

    def delete_missing_and_moved(self) -> int:
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "DELETE FROM lectures WHERE status IN ('missing', 'moved')"
                )
                return cur.rowcount

    def get_record(self, wav_path: str) -> dict[str, object] | None:
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM lectures WHERE wav_path = ?", (wav_path,)
            ).fetchone()
            return self._row_to_dict(row) if row is not None else None

    def get_records_map(self) -> dict[str, dict[str, object]]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM lectures").fetchall()
            return {row["wav_path"]: self._row_to_dict(row) for row in rows}

    def list_records(self) -> list[dict[str, object]]:
        """Return every record; filtering happens once in Python (GUI layer)."""
        query = "SELECT * FROM lectures ORDER BY rel_key ASC, wav_path ASC"
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(query).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def update_records_for_mp3(
        self,
        mp3_path: str,
        mp3_size: int | None,
        mp3_checksum: str,
        set_id: str | None = None,
        meta_summary: str | None = None,
        note_suffix: str | None = None,
    ) -> list[dict[str, object]]:
        """Sync MP3 size/checksum and metadata summary after Mutagen edits."""
        now = self.now_iso()
        updated: list[dict[str, object]] = []
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM lectures WHERE mp3_path = ? AND status != 'moved'",
                (mp3_path,),
            ).fetchall()
            if not rows:
                return []
            with conn:
                for row in rows:
                    rec = self._row_to_dict(row)
                    rec["mp3_size"] = mp3_size
                    rec["mp3_checksum"] = mp3_checksum
                    if set_id is not None:
                        rec["set_id"] = set_id
                    if meta_summary is not None:
                        rec["meta_summary"] = meta_summary
                    if str(rec.get("file_state") or "") == "mp3_altered":
                        rec["file_state"] = "ok"
                    if note_suffix:
                        rec["notes"] = note_suffix
                    rec["updated_at"] = now
                    conn.execute(self._UPSERT_SQL, self._normalize_record_tuple(rec, now))
                    updated.append(rec)
        return updated

    def clear_all(self) -> None:
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM lectures")
        self.logger.warning("Cleared all entries from SQLite lecture index.")

    # -----------------------------------------------------------------------
    # Album Sets / Lecture Series CRUD
    # -----------------------------------------------------------------------

    def _row_to_album_set(self, row: sqlite3.Row) -> AlbumSet:
        try:
            custom_raw = json.loads(row["custom_tags_json"] or "{}")
            custom_tags = (
                {str(k): str(v) for k, v in custom_raw.items()}
                if isinstance(custom_raw, dict)
                else {}
            )
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            self.logger.warning(
                "Ignoring invalid custom_tags_json for album set %s: %s",
                row["set_id"],
                exc,
            )
            custom_tags = {}
        return AlbumSet(
            set_id=str(row["set_id"]),
            name=str(row["name"]),
            series=str(row["series"] or ""),
            term=str(row["term"] or ""),
            mirror_term_to_group=bool(row["mirror_term_to_group"]),
            album_artist=str(row["album_artist"] or ""),
            default_speaker=str(row["default_speaker"] or ""),
            default_datetime=str(row["default_datetime"] or ""),
            default_genre=str(row["default_genre"] or "Lecture"),
            publisher=str(row["publisher"] or ""),
            language=str(row["language"] or ""),
            cover_art_path=str(row["cover_art_path"] or ""),
            default_comment=str(row["default_comment"] or ""),
            podcast_mode=bool(row["podcast_mode"]),
            custom_tags=custom_tags,
            updated_at=str(row["updated_at"] or ""),
        )

    def list_album_sets(self) -> list[AlbumSet]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM album_sets ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
            return [self._row_to_album_set(r) for r in rows]

    def get_album_set(self, set_id: str) -> AlbumSet | None:
        if not set_id:
            return None
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM album_sets WHERE set_id = ?", (set_id,)
            ).fetchone()
            return self._row_to_album_set(row) if row is not None else None

    def get_album_set_by_name(self, name: str) -> AlbumSet | None:
        if not name:
            return None
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM album_sets WHERE name = ?", (name,)
            ).fetchone()
            return self._row_to_album_set(row) if row is not None else None

    def upsert_album_set(self, album_set: AlbumSet) -> AlbumSet:
        now = self.now_iso()
        saved = AlbumSet(
            set_id=album_set.set_id,
            name=album_set.name.strip(),
            series=album_set.series.strip(),
            term=album_set.term.strip(),
            mirror_term_to_group=bool(album_set.mirror_term_to_group),
            album_artist=album_set.album_artist.strip(),
            default_speaker=album_set.default_speaker.strip(),
            default_datetime=album_set.default_datetime.strip(),
            default_genre=album_set.default_genre.strip(),
            publisher=album_set.publisher.strip(),
            language=album_set.language.strip(),
            cover_art_path=album_set.cover_art_path.strip(),
            default_comment=album_set.default_comment.strip(),
            podcast_mode=bool(album_set.podcast_mode),
            custom_tags={
                str(k).strip(): str(v)
                for k, v in album_set.custom_tags.items()
                if str(k).strip()
            },
            updated_at=album_set.updated_at or now,
        )
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO album_sets (
                        set_id, name, series, term, mirror_term_to_group,
                        album_artist, default_speaker, default_datetime,
                        default_genre, publisher, language, cover_art_path,
                        default_comment, podcast_mode, custom_tags_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(set_id) DO UPDATE SET
                        name = excluded.name,
                        series = excluded.series,
                        term = excluded.term,
                        mirror_term_to_group = excluded.mirror_term_to_group,
                        album_artist = excluded.album_artist,
                        default_speaker = excluded.default_speaker,
                        default_datetime = excluded.default_datetime,
                        default_genre = excluded.default_genre,
                        publisher = excluded.publisher,
                        language = excluded.language,
                        cover_art_path = excluded.cover_art_path,
                        default_comment = excluded.default_comment,
                        podcast_mode = excluded.podcast_mode,
                        custom_tags_json = excluded.custom_tags_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        saved.set_id,
                        saved.name,
                        saved.series,
                        saved.term,
                        1 if saved.mirror_term_to_group else 0,
                        saved.album_artist,
                        saved.default_speaker,
                        saved.default_datetime,
                        saved.default_genre,
                        saved.publisher,
                        saved.language,
                        saved.cover_art_path,
                        saved.default_comment,
                        1 if saved.podcast_mode else 0,
                        json.dumps(saved.custom_tags),
                        saved.updated_at,
                    ),
                )
        return saved

    def delete_album_set(self, set_id: str) -> int:
        if not set_id:
            return 0
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "DELETE FROM album_sets WHERE set_id = ?", (set_id,)
                )
                return cur.rowcount

    # -----------------------------------------------------------------------
    # Auto Namer Series Mapping
    # -----------------------------------------------------------------------

    @staticmethod
    def _row_to_namer_series(row: sqlite3.Row) -> NamerSeries:
        return NamerSeries(
            series_id=str(row["series_id"]),
            week_number=int(row["week_number"]),
            name=str(row["name"]),
            term=str(row["term"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )

    def list_namer_series(self) -> list[NamerSeries]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM namer_series ORDER BY week_number ASC"
            ).fetchall()
            return [self._row_to_namer_series(row) for row in rows]

    def get_namer_series(self, series_id: str) -> NamerSeries | None:
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM namer_series WHERE series_id = ?", (series_id,)
            ).fetchone()
            return self._row_to_namer_series(row) if row is not None else None

    def upsert_namer_series(self, entry: NamerSeries) -> NamerSeries:
        now = self.now_iso()
        stored = NamerSeries(
            series_id=entry.series_id,
            week_number=int(entry.week_number),
            name=entry.name.strip(),
            term=entry.term.strip(),
            updated_at=entry.updated_at or now,
        )
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO namer_series
                        (series_id, week_number, name, term, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(series_id) DO UPDATE SET
                        week_number = excluded.week_number,
                        name = excluded.name,
                        term = excluded.term,
                        updated_at = excluded.updated_at
                    """,
                    (
                        stored.series_id,
                        stored.week_number,
                        stored.name,
                        stored.term,
                        stored.updated_at,
                    ),
                )
        return stored

    def delete_namer_series(self, series_id: str) -> int:
        if not series_id:
            return 0
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "DELETE FROM namer_series WHERE series_id = ?", (series_id,)
                )
                return cur.rowcount

    def rename_namer_series(self, old_name: str, new_name: str) -> int:
        old_clean = old_name.strip()
        new_clean = new_name.strip()
        if not old_clean or not new_clean or old_clean == new_clean:
            return 0
        now = self.now_iso()
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "UPDATE namer_series SET name = ?, updated_at = ? WHERE name = ?",
                    (new_clean, now, old_clean),
                )
                return cur.rowcount

    def namer_series_week_map(self) -> dict[int, str]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT week_number, name FROM namer_series"
            ).fetchall()
            return {int(row["week_number"]): str(row["name"]) for row in rows}

    def rekey_paths(self, mapping: dict[str, str]) -> int:
        """Rewrite path columns using an old->new absolute path mapping."""
        if not mapping:
            return 0
        now = self.now_iso()
        path_fields = (
            "wav_path",
            "mp3_path",
            "flac_path",
            "previous_wav_path",
            "old_mp3_path",
        )
        updated = 0
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM lectures").fetchall()
            with conn:
                for row in rows:
                    rec = self._row_to_dict(row)
                    changed = False
                    for field in path_fields:
                        value = str(rec.get(field) or "")
                        if value in mapping:
                            rec[field] = mapping[value]
                            changed = True
                    if not changed:
                        continue
                    conn.execute(
                        "DELETE FROM lectures WHERE wav_path = ?", (row["wav_path"],)
                    )
                    rec["updated_at"] = now
                    conn.execute(
                        self._UPSERT_SQL, self._normalize_record_tuple(rec, now)
                    )
                    updated += 1
        return updated

    # -----------------------------------------------------------------------
    # Auto Namer Unused Files Persistence
    # -----------------------------------------------------------------------

    def list_namer_unused_keys(self) -> set[str]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT source_key FROM namer_unused").fetchall()
            return {str(row["source_key"]) for row in rows}

    def mark_namer_unused(self, source_key: str) -> None:
        if not source_key:
            return
        now = self.now_iso()
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO namer_unused (source_key, marked_at)
                    VALUES (?, ?)
                    ON CONFLICT(source_key) DO UPDATE SET
                        marked_at = excluded.marked_at
                    """,
                    (source_key, now),
                )

    def unmark_namer_unused(self, source_key: str) -> int:
        if not source_key:
            return 0
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "DELETE FROM namer_unused WHERE source_key = ?", (source_key,)
                )
                return cur.rowcount

    # -----------------------------------------------------------------------
    # Auto Namer "Needs editing" queue
    # -----------------------------------------------------------------------

    def namer_edit_map(self) -> dict[str, dict[str, str]]:
        """Return ``source_key -> {source_path, note}`` for marked files."""
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT source_key, source_path, note FROM namer_edit_queue"
            ).fetchall()
            return {
                str(row["source_key"]): {
                    "source_path": str(row["source_path"] or ""),
                    "note": str(row["note"] or ""),
                }
                for row in rows
            }

    def namer_edit_map_by_path(self) -> dict[str, str]:
        """Return ``source_path -> note`` for the Library display."""
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT source_path, note FROM namer_edit_queue WHERE source_path <> ''"
            ).fetchall()
            return {
                str(row["source_path"]): str(row["note"] or "") for row in rows
            }

    def list_namer_edit_keys(self) -> set[str]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT source_key FROM namer_edit_queue").fetchall()
            return {str(row["source_key"]) for row in rows}

    def upsert_namer_edit(
        self, source_key: str, source_path: str, note: str = ""
    ) -> None:
        if not source_key:
            return
        now = self.now_iso()
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO namer_edit_queue
                        (source_key, source_path, note, marked_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(source_key) DO UPDATE SET
                        source_path = excluded.source_path,
                        note = excluded.note,
                        marked_at = excluded.marked_at
                    """,
                    (source_key, source_path, note.strip(), now),
                )

    def remove_namer_edit(self, source_key: str) -> int:
        if not source_key:
            return 0
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "DELETE FROM namer_edit_queue WHERE source_key = ?", (source_key,)
                )
                return cur.rowcount
