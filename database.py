"""Dualer Datenbank-Layer (SQLite lokal + PostgreSQL/Neon in der Cloud).

Wenn DATABASE_URL (postgres:// oder postgresql://) gesetzt ist, wird automatisch
PostgreSQL (z. B. kostenloses Neon.tech) genutzt — ansonsten lokal SQLite (WAL-Modus).
"""

from __future__ import annotations

import json
import logging
import random
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

logger = logging.getLogger("database")

from config import settings
from song_parser import extract_media_ids, generate_bracket_seed_order

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None


# Fest ausgeschlossene Songs (werden ohne Vote-Reset & ohne JSON-Änderung als Freilos behandelt)
DEFAULT_DISQUALIFIED_SPOTIFY_IDS = frozenset({"3SSgZ8RyjaCinKAz1GlkVu"})
DEFAULT_DISQUALIFIED_PAIRS = frozenset({("lass leben", "große zeit"), ("lass leben", "grosse zeit")})


def is_default_disqualified_song(song: dict[str, Any] | None) -> bool:
    if not song:
        return False
    sp_id = (song.get("spotify_id") or "").strip()
    if sp_id and sp_id in DEFAULT_DISQUALIFIED_SPOTIFY_IDS:
        return True
    artist = (song.get("artist") or "").strip().lower()
    title = (song.get("title") or "").strip().lower()
    return (artist, title) in DEFAULT_DISQUALIFIED_PAIRS


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_postgres_url(url: str) -> str:
    cleaned = (url or "").strip()
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://") :]
    return cleaned


class _DBSession:
    """Einheitliche Execute-Schnittstelle über SQLite und PostgreSQL."""

    def __init__(self, conn: Any, is_postgres: bool) -> None:
        self.conn = conn
        self.is_postgres = is_postgres

    def _adapt_sql(self, sql: str) -> str:
        if self.is_postgres:
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> Any:
        adapted = self._adapt_sql(sql)
        if self.is_postgres:
            cur = self.conn.cursor()
            cur.execute(adapted, tuple(params))
            return cur
        return self.conn.execute(adapted, tuple(params))

    def fetchone(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> dict[str, Any] | None:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        if self.is_postgres:
            cur.close()
        return dict(row) if row is not None else None

    def fetchall(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> list[dict[str, Any]]:
        cur = self.execute(sql, params)
        rows = cur.fetchall()
        if self.is_postgres:
            cur.close()
        return [dict(r) for r in rows]


class Database:
    def __init__(self, db_path: str | None = None, database_url: str | None = None) -> None:
        raw_url = database_url if database_url is not None else settings.database_url
        # Wenn explizit ein lokaler db_path übergeben wurde (z. B. in Tests), SQLite erzwingen
        if db_path is not None and not database_url:
            raw_url = ""
        self.database_url = normalize_postgres_url(raw_url)
        self.is_postgres = self.database_url.startswith("postgresql://")
        self.db_path = db_path or settings.database_path

        if self.is_postgres and psycopg is None:
            raise RuntimeError(
                "DATABASE_URL zeigt auf PostgreSQL, aber 'psycopg' ist nicht installiert. "
                "Bitte 'pip install -r requirements.txt' ausführen."
            )

        self._schema_ready = False
        self._initializing_schema = False
        if self.is_postgres:
            # Nicht beim Import abstürzen, falls Neon gerade aus dem Schlaf aufwacht -> Uvicorn startet sofort!
            try:
                self.init_db()
            except Exception as exc:
                logger.warning(
                    "Neon/Postgres beim Start noch nicht bereit (%s) — init_db wird beim ersten Request nachgeholt.",
                    exc,
                )
        else:
            self.init_db()

    @property
    def backend_name(self) -> str:
        return "PostgreSQL (Cloud)" if self.is_postgres else "SQLite (Lokal)"

    def _open_postgres_connection(self) -> Any:
        delays = (0.5, 1.5, 3.0)
        last_exc: Exception | None = None
        for attempt in range(len(delays) + 1):
            try:
                return psycopg.connect(
                    self.database_url,
                    row_factory=dict_row,
                    connect_timeout=10,
                )
            except Exception as exc:
                last_exc = exc
                if attempt < len(delays):
                    logger.warning(
                        "Postgres-Verbindung Versuch %d fehlgeschlagen (%s) — neuer Versuch in %.1fs...",
                        attempt + 1,
                        exc,
                        delays[attempt],
                    )
                    time.sleep(delays[attempt])
        assert last_exc is not None
        raise last_exc

    @contextmanager
    def connect(self) -> Iterator[_DBSession]:
        if self.is_postgres:
            if not self._schema_ready and not self._initializing_schema:
                self.init_db()
            conn = self._open_postgres_connection()
            try:
                yield _DBSession(conn, is_postgres=True)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        else:
            conn = sqlite3.connect(self.db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield _DBSession(conn, is_postgres=False)
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_db(self) -> None:
        if self._initializing_schema:
            return
        self._initializing_schema = True
        try:
            self._run_init_db_statements()
            self._schema_ready = True
        finally:
            self._initializing_schema = False

    def _run_init_db_statements(self) -> None:
        id_pk = "SERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        statements = [
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS songs (
                id {id_pk},
                seed INTEGER UNIQUE NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL DEFAULT '',
                play_count INTEGER NOT NULL DEFAULT 1,
                url TEXT NOT NULL DEFAULT '',
                youtube_id TEXT NOT NULL DEFAULT '',
                spotify_id TEXT NOT NULL DEFAULT '',
                thumbnail TEXT NOT NULL DEFAULT '',
                source_bot TEXT NOT NULL DEFAULT ''
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS raw_songs (
                id {id_pk},
                norm_key TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL DEFAULT '',
                play_count INTEGER NOT NULL DEFAULT 1,
                url TEXT NOT NULL DEFAULT '',
                youtube_id TEXT NOT NULL DEFAULT '',
                spotify_id TEXT NOT NULL DEFAULT '',
                thumbnail TEXT NOT NULL DEFAULT '',
                source_bot TEXT NOT NULL DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS participants (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                username_lower TEXT UNIQUE NOT NULL,
                edit_token TEXT NOT NULL,
                picks_json TEXT NOT NULL DEFAULT '{}',
                winner_song_id INTEGER,
                is_completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
            """,
        ]

        with self.connect() as db:
            for stmt in statements:
                db.execute(stmt)

            defaults = {
                "tournament_title": settings.tournament_title,
                "status": "open",
                "reveal_results": "1",
                "scoring_mode": "gentle",
                "draw_mode": "random",
                "bracket_draw_seed": "2026",
                "disqualified_song_ids": "[]",
                "last_scan_info": "",
            }
            for k, v in defaults.items():
                db.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )

    # --- Settings ---
    def get_settings(self) -> dict[str, str]:
        with self.connect() as db:
            rows = db.fetchall("SELECT key, value FROM settings")
            return {r["key"]: r["value"] for r in rows}

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (key, value),
            )

    # --- Songs ---
    def get_songs(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            return db.fetchall("SELECT * FROM songs ORDER BY seed ASC")

    def get_raw_songs(self, limit: int = 250) -> list[dict[str, Any]]:
        with self.connect() as db:
            return db.fetchall(
                "SELECT * FROM raw_songs ORDER BY play_count DESC, title ASC LIMIT ?",
                (limit,),
            )

    def get_bracket_size(self, song_count: int | None = None) -> int:
        """Gibt die benötigte Baumgröße (kleinste Zweierpotenz >= song_count, bis 128) zurück.
        Bei z. B. 83 Songs wird 128 zurückgegeben (Top 45 Freilos + 19 Quali-Duelle -> Runde der 64).
        """
        count = song_count if song_count is not None else len(self.get_songs())
        if count < 2:
            return 0
        size = 2
        while size < count and size < 128:
            size *= 2
        return size

    def save_scraped_and_top_songs(
        self,
        ranked_songs: list[dict[str, Any]],
        max_songs: int = 128,
        scan_info: str = "",
        reset_participants: bool = True,
        exact_count: bool = False,
    ) -> dict[str, Any]:
        """Speichert alle gescannten Songs in raw_songs und die Top-Songs in songs.

        Wenn exact_count=True (z. B. beim JSON-Upload oder 83 Songs mit 19x-Tie-Inclusion),
        werden exakt min(max_songs, len(ranked_songs)) Songs übernommen (inkl. automatischer Freilose).
        """
        total_found = len(ranked_songs)
        target_count = min(max_songs, total_found)
        if exact_count:
            valid_size = target_count
        else:
            valid_size = 0
            for size in (128, 64, 32, 16, 8, 4, 2):
                if target_count >= size:
                    valid_size = size
                    break
            if valid_size == 0:
                valid_size = target_count

        top_songs = ranked_songs[:valid_size]

        with self.connect() as db:
            db.execute("DELETE FROM raw_songs")
            for idx, s in enumerate(ranked_songs):
                norm_key = s.get("norm_key") or f"idx:{idx}:{s.get('title', '')}"
                db.execute(
                    """
                    INSERT INTO raw_songs
                    (norm_key, title, artist, play_count, url, youtube_id, spotify_id, thumbnail, source_bot)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (norm_key) DO UPDATE SET
                        title = EXCLUDED.title,
                        artist = EXCLUDED.artist,
                        play_count = EXCLUDED.play_count,
                        url = EXCLUDED.url,
                        youtube_id = EXCLUDED.youtube_id,
                        spotify_id = EXCLUDED.spotify_id,
                        thumbnail = EXCLUDED.thumbnail,
                        source_bot = EXCLUDED.source_bot
                    """,
                    (
                        norm_key,
                        s.get("title", "Unbekannter Song"),
                        s.get("artist", ""),
                        int(s.get("play_count", 1)),
                        s.get("url", ""),
                        s.get("youtube_id", ""),
                        s.get("spotify_id", ""),
                        s.get("thumbnail", ""),
                        s.get("source_bot", ""),
                    ),
                )

            db.execute("DELETE FROM songs")
            if self.is_postgres:
                db.execute("ALTER SEQUENCE songs_id_seq RESTART WITH 1")
            else:
                db.execute("DELETE FROM sqlite_sequence WHERE name='songs'")

            for seed, s in enumerate(top_songs, start=1):
                yt_id = s.get("youtube_id", "") or ""
                sp_id = s.get("spotify_id", "") or ""
                url = s.get("url", "") or ""
                if url and not (yt_id or sp_id):
                    yt_id, sp_id, canon_url = extract_media_ids(url)
                    url = canon_url or url
                thumb = s.get("thumbnail", "") or (
                    f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg" if yt_id else ""
                )
                db.execute(
                    """
                    INSERT INTO songs
                    (seed, title, artist, play_count, url, youtube_id, spotify_id, thumbnail, source_bot)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        seed,
                        s.get("title", f"Song #{seed}"),
                        s.get("artist", ""),
                        int(s.get("play_count", 1)),
                        url,
                        yt_id,
                        sp_id,
                        thumb,
                        s.get("source_bot", ""),
                    ),
                )

            if reset_participants:
                db.execute("DELETE FROM participants")

            if scan_info:
                db.execute(
                    "INSERT INTO settings (key, value) VALUES ('last_scan_info', ?) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (scan_info,),
                )

        return {
            "total_scraped": total_found,
            "bracket_size": len(top_songs),
            "reset_participants": reset_participants,
        }

    def update_song(self, song_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"title", "artist", "play_count", "url", "youtube_id", "spotify_id", "thumbnail"}
        filtered = {k: v for k, v in updates.items() if k in allowed and v is not None}
        if not filtered:
            return None

        if "url" in filtered:
            yt_id, sp_id, canon_url = extract_media_ids(filtered["url"])
            if yt_id:
                filtered["youtube_id"] = yt_id
                filtered["url"] = canon_url
                if not filtered.get("thumbnail"):
                    filtered["thumbnail"] = f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg"
            elif sp_id:
                filtered["spotify_id"] = sp_id
                filtered["url"] = canon_url

        set_clause = ", ".join(f"{k} = ?" for k in filtered)
        values = list(filtered.values()) + [song_id]

        with self.connect() as db:
            db.execute(f"UPDATE songs SET {set_clause} WHERE id = ?", values)
            return db.fetchone("SELECT * FROM songs WHERE id = ?", (song_id,))

    def reshuffle_bracket(self, reset_participants: bool = True) -> str:
        """Erzeugt einen neuen zufälligen Auslosungs-Seed für die Runde der 64 (Quali bleibt unverändert)."""
        new_seed = str(secrets.randbelow(900_000_000) + 100_000_000)
        self.set_setting("draw_mode", "random")
        self.set_setting("bracket_draw_seed", new_seed)
        if reset_participants:
            self.reset_participants()
        return new_seed

    def get_disqualified_song_ids(self) -> set[int]:
        """Gibt alle disqualifizierten Song-IDs zurück (Default-Blocklist + Admin-Einstellung)."""
        cfg = self.get_settings()
        dq_ids: set[int] = set()
        try:
            raw = json.loads(cfg.get("disqualified_song_ids") or "[]")
            if isinstance(raw, list):
                dq_ids.update(int(x) for x in raw if str(x).isdigit())
        except (ValueError, TypeError):
            pass

        for s in self.get_songs():
            if is_default_disqualified_song(s):
                dq_ids.add(int(s["id"]))
        return dq_ids

    def set_song_disqualified(self, song_id: int, disqualified: bool) -> set[int]:
        cfg = self.get_settings()
        current: set[int] = set()
        try:
            raw = json.loads(cfg.get("disqualified_song_ids") or "[]")
            if isinstance(raw, list):
                current.update(int(x) for x in raw if str(x).isdigit())
        except (ValueError, TypeError):
            pass
        if disqualified:
            current.add(int(song_id))
        else:
            current.discard(int(song_id))
        self.set_setting("disqualified_song_ids", json.dumps(sorted(current)))
        return self.get_disqualified_song_ids()

    def get_active_songs(self) -> list[dict[str, Any]]:
        """Gibt alle aktiven (nicht disqualifizierten) Songs in Seed-Reihenfolge zurück."""
        dq = self.get_disqualified_song_ids()
        return [s for s in self.get_songs() if int(s["id"]) not in dq]

    def get_seeded_bracket_slots(
        self, participant_id: str | None = None, include_disqualified: bool = False
    ) -> list[dict[str, Any] | None]:
        """Gibt die Songs in der Turnierbaum-Reihenfolge (Slot 0..P-1) zurück.

        Bei draw_mode == 'random' (Standard):
        - Jedes Mitglied (participant_id) bekommt seine EIGENE zufällige Auslosung der Quali
          und der Runde der 64 (deterministisch aus bracket_draw_seed + participant_id).
        - Disqualifizierte Songs werden ERST NACH der Auslosung durch None (Freilos) ersetzt,
          sodass sich kein einziger anderer Slot verschiebt und alle bestehenden Votes erhalten bleiben!
        """
        songs = self.get_songs()
        if len(songs) < 2:
            return []
        size = self.get_bracket_size(len(songs))
        by_seed = {s["seed"]: s for s in songs[:size]}
        order = generate_bracket_seed_order(size)
        base_slots: list[dict[str, Any] | None] = [by_seed.get(seed) for seed in order]

        cfg = self.get_settings()
        draw_mode = cfg.get("draw_mode", "random")

        result_slots: list[dict[str, Any] | None]
        if draw_mode != "random" or not participant_id:
            result_slots = base_slots
        else:
            draw_seed = cfg.get("bracket_draw_seed", "2026")
            rng = random.Random(f"{draw_seed}:{participant_id}")
            has_play_in = len(songs) < size

            if has_play_in:
                bye_count = size - len(songs)
                bye_songs = [s for s in songs[:size] if s["seed"] <= bye_count]
                quali_songs = [s for s in songs[:size] if s["seed"] > bye_count]

                rng.shuffle(quali_songs)
                quali_pairs: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = [
                    (quali_songs[2 * i], quali_songs[2 * i + 1])
                    for i in range(len(quali_songs) // 2)
                ]
                if len(quali_songs) % 2 == 1:
                    quali_pairs.append((quali_songs[-1], None))

                pairs: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = [
                    (s, None) for s in bye_songs
                ] + quali_pairs
                rng.shuffle(pairs)
                shuffled: list[dict[str, Any] | None] = []
                for a, b in pairs:
                    shuffled.append(a)
                    shuffled.append(b)
                result_slots = shuffled
            else:
                shuffled_all = list(base_slots)
                rng.shuffle(shuffled_all)
                result_slots = shuffled_all

        if include_disqualified:
            return result_slots

        dq_ids = self.get_disqualified_song_ids()
        if not dq_ids:
            return result_slots
        return [None if (s is not None and int(s["id"]) in dq_ids) else s for s in result_slots]

    def get_slots_for_participant(self, participant_id: str) -> list[dict[str, Any] | None]:
        return self.get_seeded_bracket_slots(participant_id=participant_id)

    # --- Participants ---
    def create_or_get_participant(
        self, username: str, edit_token: str | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Erstellt einen neuen Teilnehmer oder gibt einen bestehenden zurück."""
        clean_name = " ".join(username.strip().split())
        if len(clean_name) < 2 or len(clean_name) > 40:
            raise ValueError("Name muss zwischen 2 und 40 Zeichen lang sein.")
        lower = clean_name.lower()

        with self.connect() as db:
            existing = db.fetchone(
                "SELECT * FROM participants WHERE username_lower = ?", (lower,)
            )
            if existing:
                if edit_token and edit_token == existing["edit_token"]:
                    return self._format_participant(existing, include_token=True), False
                return self._format_participant(existing, include_token=False), False

            participant_id = secrets.token_urlsafe(10)
            new_token = secrets.token_urlsafe(16)
            now = utc_now_iso()
            db.execute(
                """
                INSERT INTO participants
                (id, username, username_lower, edit_token, picks_json, is_completed, created_at, updated_at)
                VALUES (?, ?, ?, ?, '{}', 0, ?, ?)
                """,
                (participant_id, clean_name, lower, new_token, now, now),
            )
            created = db.fetchone(
                "SELECT * FROM participants WHERE id = ?", (participant_id,)
            )
            return self._format_participant(created, include_token=True), True

    def get_participant(self, participant_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.fetchone(
                "SELECT * FROM participants WHERE id = ?", (participant_id,)
            )
            return self._format_participant(row, include_token=False) if row else None

    def save_participant_picks(
        self,
        participant_id: str,
        edit_token: str,
        picks: dict[str, int],
        winner_song_id: int | None,
        is_completed: bool,
    ) -> dict[str, Any]:
        with self.connect() as db:
            row = db.fetchone(
                "SELECT * FROM participants WHERE id = ?", (participant_id,)
            )
            if not row:
                raise KeyError("Teilnehmer nicht gefunden.")
            if row["edit_token"] != edit_token:
                raise PermissionError("Ungültiger Bearbeitungs-Token für diesen Teilnehmer.")

            now = utc_now_iso()
            completed_at = now if is_completed else None
            db.execute(
                """
                UPDATE participants
                SET picks_json = ?, winner_song_id = ?, is_completed = ?,
                    updated_at = ?, completed_at = COALESCE(completed_at, ?)
                WHERE id = ?
                """,
                (
                    json.dumps(picks),
                    winner_song_id,
                    1 if is_completed else 0,
                    now,
                    completed_at,
                    participant_id,
                ),
            )
            updated = db.fetchone(
                "SELECT * FROM participants WHERE id = ?", (participant_id,)
            )
            return self._format_participant(updated, include_token=True)

    def list_participants(self, completed_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM participants"
        if completed_only:
            query += " WHERE is_completed = 1"
        query += " ORDER BY is_completed DESC, updated_at DESC"
        with self.connect() as db:
            rows = db.fetchall(query)
            return [self._format_participant(r, include_token=False) for r in rows]

    def delete_participant(self, participant_id: str) -> bool:
        with self.connect() as db:
            cur = db.execute("DELETE FROM participants WHERE id = ?", (participant_id,))
            deleted = cur.rowcount > 0
            if self.is_postgres:
                cur.close()
            return deleted

    def reset_participants(self) -> int:
        with self.connect() as db:
            cur = db.execute("DELETE FROM participants")
            count = cur.rowcount
            if self.is_postgres:
                cur.close()
            return count

    @staticmethod
    def _format_participant(row: dict[str, Any], include_token: bool) -> dict[str, Any]:
        picks = {}
        try:
            picks = json.loads(row.get("picks_json") or "{}")
        except json.JSONDecodeError:
            picks = {}
        out = {
            "id": row["id"],
            "username": row["username"],
            "picks": picks,
            "winner_song_id": row["winner_song_id"],
            "is_completed": bool(row["is_completed"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
        }
        if include_token:
            out["edit_token"] = row["edit_token"]
        return out
