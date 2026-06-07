from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, UTC
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class SQLiteStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def conn(self):
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    def init_db(self) -> None:
        with self.conn() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS songs(
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    album TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS sessions(
                    session_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    finished_at TEXT,
                    plan_json TEXT,
                    memory_note TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS session_messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS session_events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS playback_events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    run_id TEXT DEFAULT '',
                    position INTEGER,
                    event_type TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    artist TEXT DEFAULT '',
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_playback_song_ended_once
                ON playback_events(session_id, position, title, artist, event_type)
                WHERE event_type='song_ended';
                CREATE TABLE IF NOT EXISTS music_style_versions(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    style_content TEXT NOT NULL,
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    def upsert_songs(self, songs: list[dict[str, Any]]) -> None:
        with self.conn() as con:
            con.executemany(
                """
                INSERT INTO songs(id, title, artist, album)
                VALUES(:id, :title, :artist, :album)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    artist=excluded.artist,
                    album=excluded.album
                """,
                songs,
            )

    def create_session(self, session_id: str) -> None:
        now = utc_now_iso()
        with self.conn() as con:
            con.execute(
                """
                INSERT OR IGNORE INTO sessions(session_id, created_at)
                VALUES(?, ?)
                """,
                (session_id, now),
            )

    def add_message(self, session_id: str, role: str, content: str) -> None:
        with self.conn() as con:
            con.execute(
                """
                INSERT INTO session_messages(session_id, role, content, created_at)
                VALUES(?, ?, ?, ?)
                """,
                (session_id, role, content, utc_now_iso()),
            )

    def add_event(self, session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        with self.conn() as con:
            con.execute(
                """
                INSERT INTO session_events(session_id, event_type, payload_json, created_at)
                VALUES(?, ?, ?, ?)
                """,
                (session_id, event_type, json.dumps(payload, ensure_ascii=False), utc_now_iso()),
            )

    def add_playback_event(self, session_id: str, payload: dict[str, Any]) -> bool:
        now = utc_now_iso()
        event_type = str(payload.get("event_type", "unknown"))
        position = payload.get("position")
        title = str(payload.get("title", ""))
        artist = str(payload.get("artist", ""))
        with self.conn() as con:
            try:
                con.execute(
                    """
                    INSERT INTO playback_events(
                        session_id, run_id, position, event_type,
                        title, artist, payload_json, created_at
                    )
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        str(payload.get("run_id", "")),
                        int(position) if position is not None else None,
                        event_type,
                        title,
                        artist,
                        json.dumps(payload, ensure_ascii=False),
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                return False
            con.execute(
                """
                INSERT INTO session_events(session_id, event_type, payload_json, created_at)
                VALUES(?, ?, ?, ?)
                """,
                (session_id, "playback_event", json.dumps(payload, ensure_ascii=False), now),
            )
        return True

    def update_plan(self, session_id: str, plan: dict[str, Any], memory_note: str = "") -> None:
        with self.conn() as con:
            con.execute(
                """
                UPDATE sessions
                SET plan_json=?, memory_note=?
                WHERE session_id=?
                """,
                (json.dumps(plan, ensure_ascii=False), memory_note, session_id),
            )

    def clear_plan(self, session_id: str) -> None:
        with self.conn() as con:
            con.execute(
                """
                UPDATE sessions
                SET plan_json=NULL, memory_note=''
                WHERE session_id=?
                """,
                (session_id,),
            )

    def finish_session(self, session_id: str) -> None:
        with self.conn() as con:
            con.execute(
                "UPDATE sessions SET finished_at=? WHERE session_id=?",
                (utc_now_iso(), session_id),
            )

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.conn() as con:
            row = con.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if not row:
                return None
            messages = con.execute(
                """
                SELECT role, content, created_at
                FROM session_messages
                WHERE session_id=?
                ORDER BY id
                """,
                (session_id,),
            ).fetchall()
            events = con.execute(
                """
                SELECT event_type, payload_json, created_at
                FROM session_events
                WHERE session_id=?
                ORDER BY id
                """,
                (session_id,),
            ).fetchall()
            playback_events = con.execute(
                """
                SELECT event_type, payload_json, created_at
                FROM playback_events
                WHERE session_id=?
                ORDER BY id
                """,
                (session_id,),
            ).fetchall()
        plan = json.loads(row["plan_json"]) if row["plan_json"] else None
        return {
            "session_id": row["session_id"],
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
            "memory_note": row["memory_note"],
            "plan": plan,
            "messages": [
                {"role": m["role"], "content": m["content"], "created_at": m["created_at"]}
                for m in messages
            ],
            "events": [
                {
                    "event_type": e["event_type"],
                    "payload": json.loads(e["payload_json"]),
                    "created_at": e["created_at"],
                }
                for e in events
            ],
            "playback_events": [
                {
                    "event_type": e["event_type"],
                    "payload": json.loads(e["payload_json"]),
                    "created_at": e["created_at"],
                }
                for e in playback_events
            ],
        }

    def list_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.conn() as con:
            rows = con.execute(
                """
                SELECT s.session_id, s.created_at, s.finished_at,
                    COUNT(m.id) AS turns,
                    COALESCE((
                        SELECT m2.content FROM session_messages m2
                        WHERE m2.session_id=s.session_id AND m2.role='user'
                        ORDER BY m2.id DESC LIMIT 1
                    ), '') AS last_user_message
                FROM sessions s
                LEFT JOIN session_messages m ON m.session_id=s.session_id
                GROUP BY s.session_id
                ORDER BY s.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def save_style_version(self, session_id: str, style_content: str, note: str) -> None:
        with self.conn() as con:
            con.execute(
                """
                INSERT INTO music_style_versions(session_id, style_content, note, created_at)
                VALUES(?, ?, ?, ?)
                """,
                (session_id, style_content, note, utc_now_iso()),
            )
