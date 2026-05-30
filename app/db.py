"""Tiny SQLite layer.

We deliberately avoid an ORM — the schema is small, the queries are explicit,
and SQLite is enough for this workload. All access goes through the helpers
here so the rest of the code never touches `sqlite3` directly.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterable

from .config import DB_PATH

_LOCK = threading.Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_user_id      INTEGER PRIMARY KEY,
    username        TEXT,
    first_name      TEXT,
    phone           TEXT,
    api_hash_id     INTEGER REFERENCES api_hashes(id),
    session_status  TEXT NOT NULL DEFAULT 'pending',
    -- pending | code_sent | password_required | active | logged_out | banned
    language        TEXT NOT NULL DEFAULT 'tj',
    paused          INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    last_seen_at    INTEGER NOT NULL,
    settings_json   TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS api_hashes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    api_id          INTEGER NOT NULL,
    api_hash        TEXT NOT NULL,
    label           TEXT,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_at      INTEGER NOT NULL,
    UNIQUE(api_id, api_hash)
);

CREATE TABLE IF NOT EXISTS login_flows (
    tg_user_id      INTEGER PRIMARY KEY,
    api_hash_id     INTEGER NOT NULL,
    phone           TEXT NOT NULL,
    phone_code_hash TEXT,
    state           TEXT NOT NULL,  -- awaiting_code | awaiting_password | done | error
    error           TEXT,
    updated_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pause_chats (
    tg_user_id      INTEGER NOT NULL,
    chat_id         INTEGER NOT NULL,
    PRIMARY KEY (tg_user_id, chat_id)
);

CREATE TABLE IF NOT EXISTS stats (
    tg_user_id      INTEGER PRIMARY KEY,
    messages        INTEGER NOT NULL DEFAULT 0,
    last_active     INTEGER
);

CREATE INDEX IF NOT EXISTS idx_users_status ON users(session_status);
"""

DEFAULT_SETTINGS = {
    "font": "fancy",
    "style": "typing",
    "speed": 50,          # 1..100
    "cursor": "▮",
}


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


_CONN: sqlite3.Connection | None = None


def get_conn() -> sqlite3.Connection:
    global _CONN
    if _CONN is None:
        _CONN = _connect()
        _CONN.executescript(_SCHEMA)
        _CONN.commit()
    return _CONN


@contextmanager
def tx():
    """Serialised write transaction (SQLite + threads)."""
    with _LOCK:
        conn = get_conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def now() -> int:
    return int(time.time())


# --------------------------------------------------------------------- users
def upsert_user(tg_user_id: int, **fields: Any) -> None:
    fields.setdefault("created_at", now())
    fields["last_seen_at"] = now()
    keys = ["tg_user_id", *fields.keys()]
    placeholders = ",".join("?" for _ in keys)
    updates = ",".join(f"{k}=excluded.{k}" for k in fields if k != "created_at")
    sql = (
        f"INSERT INTO users ({','.join(keys)}) VALUES ({placeholders}) "
        f"ON CONFLICT(tg_user_id) DO UPDATE SET {updates}"
    )
    with tx() as c:
        c.execute(sql, [tg_user_id, *fields.values()])


def get_user(tg_user_id: int) -> dict | None:
    row = get_conn().execute(
        "SELECT * FROM users WHERE tg_user_id=?", (tg_user_id,)
    ).fetchone()
    return _user_row(row) if row else None


def list_users(limit: int = 200, offset: int = 0) -> list[dict]:
    rows = get_conn().execute(
        "SELECT * FROM users ORDER BY last_seen_at DESC LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    return [_user_row(r) for r in rows]


def count_users() -> int:
    return get_conn().execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]


def set_user_settings(tg_user_id: int, settings: dict) -> None:
    with tx() as c:
        c.execute(
            "UPDATE users SET settings_json=?, last_seen_at=? WHERE tg_user_id=?",
            (json.dumps(settings, ensure_ascii=False), now(), tg_user_id),
        )


def set_user_status(tg_user_id: int, status: str) -> None:
    with tx() as c:
        c.execute(
            "UPDATE users SET session_status=?, last_seen_at=? WHERE tg_user_id=?",
            (status, now(), tg_user_id),
        )


def set_user_paused(tg_user_id: int, paused: bool) -> None:
    with tx() as c:
        c.execute(
            "UPDATE users SET paused=?, last_seen_at=? WHERE tg_user_id=?",
            (1 if paused else 0, now(), tg_user_id),
        )


def set_user_language(tg_user_id: int, lang: str) -> None:
    with tx() as c:
        c.execute(
            "UPDATE users SET language=?, last_seen_at=? WHERE tg_user_id=?",
            (lang, now(), tg_user_id),
        )


def delete_user(tg_user_id: int) -> None:
    with tx() as c:
        c.execute("DELETE FROM stats WHERE tg_user_id=?", (tg_user_id,))
        c.execute("DELETE FROM pause_chats WHERE tg_user_id=?", (tg_user_id,))
        c.execute("DELETE FROM login_flows WHERE tg_user_id=?", (tg_user_id,))
        c.execute("DELETE FROM users WHERE tg_user_id=?", (tg_user_id,))


def _user_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        d["settings"] = json.loads(d.pop("settings_json") or "{}")
    except json.JSONDecodeError:
        d["settings"] = {}
    # fill missing keys with defaults
    merged = dict(DEFAULT_SETTINGS)
    merged.update(d["settings"])
    d["settings"] = merged
    d["paused"] = bool(d["paused"])
    return d


# ----------------------------------------------------------------- api_hashes
def add_api_hash(api_id: int, api_hash: str, label: str | None = None) -> int:
    with tx() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO api_hashes (api_id, api_hash, label, created_at) "
            "VALUES (?, ?, ?, ?)",
            (api_id, api_hash, label, now()),
        )
        if cur.lastrowid:
            return cur.lastrowid
        row = c.execute(
            "SELECT id FROM api_hashes WHERE api_id=? AND api_hash=?",
            (api_id, api_hash),
        ).fetchone()
        return row["id"]


def list_api_hashes() -> list[dict]:
    rows = get_conn().execute(
        "SELECT h.*, "
        "       (SELECT COUNT(*) FROM users u WHERE u.api_hash_id = h.id) AS used "
        "FROM api_hashes h ORDER BY h.id"
    ).fetchall()
    return [dict(r) for r in rows]


def delete_api_hash(api_hash_id: int) -> None:
    with tx() as c:
        c.execute("DELETE FROM api_hashes WHERE id=?", (api_hash_id,))


def toggle_api_hash(api_hash_id: int, enabled: bool) -> None:
    with tx() as c:
        c.execute(
            "UPDATE api_hashes SET enabled=? WHERE id=?",
            (1 if enabled else 0, api_hash_id),
        )


def pick_api_hash(max_users: int) -> dict | None:
    """Return the least-loaded enabled api_hash with capacity remaining."""
    row = get_conn().execute(
        """
        SELECT h.*, COUNT(u.tg_user_id) AS used
          FROM api_hashes h
          LEFT JOIN users u ON u.api_hash_id = h.id
         WHERE h.enabled = 1
         GROUP BY h.id
        HAVING used < ?
         ORDER BY used ASC, h.id ASC
         LIMIT 1
        """,
        (max_users,),
    ).fetchone()
    return dict(row) if row else None


def get_api_hash(api_hash_id: int) -> dict | None:
    row = get_conn().execute(
        "SELECT * FROM api_hashes WHERE id=?", (api_hash_id,)
    ).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- login_flows
def save_login_flow(tg_user_id: int, **fields: Any) -> None:
    fields["updated_at"] = now()
    keys = ["tg_user_id", *fields.keys()]
    placeholders = ",".join("?" for _ in keys)
    updates = ",".join(f"{k}=excluded.{k}" for k in fields)
    sql = (
        f"INSERT INTO login_flows ({','.join(keys)}) VALUES ({placeholders}) "
        f"ON CONFLICT(tg_user_id) DO UPDATE SET {updates}"
    )
    with tx() as c:
        c.execute(sql, [tg_user_id, *fields.values()])


def get_login_flow(tg_user_id: int) -> dict | None:
    row = get_conn().execute(
        "SELECT * FROM login_flows WHERE tg_user_id=?", (tg_user_id,)
    ).fetchone()
    return dict(row) if row else None


def clear_login_flow(tg_user_id: int) -> None:
    with tx() as c:
        c.execute("DELETE FROM login_flows WHERE tg_user_id=?", (tg_user_id,))


# ----------------------------------------------------------------- pause_chats
def add_pause_chat(tg_user_id: int, chat_id: int) -> None:
    with tx() as c:
        c.execute(
            "INSERT OR IGNORE INTO pause_chats (tg_user_id, chat_id) VALUES (?, ?)",
            (tg_user_id, chat_id),
        )


def remove_pause_chat(tg_user_id: int, chat_id: int) -> None:
    with tx() as c:
        c.execute(
            "DELETE FROM pause_chats WHERE tg_user_id=? AND chat_id=?",
            (tg_user_id, chat_id),
        )


def list_pause_chats(tg_user_id: int) -> list[int]:
    rows = get_conn().execute(
        "SELECT chat_id FROM pause_chats WHERE tg_user_id=?", (tg_user_id,)
    ).fetchall()
    return [r["chat_id"] for r in rows]


# ---------------------------------------------------------------------- stats
def bump_stats(tg_user_id: int) -> None:
    with tx() as c:
        c.execute(
            """
            INSERT INTO stats (tg_user_id, messages, last_active)
                 VALUES (?, 1, ?)
            ON CONFLICT(tg_user_id) DO UPDATE
                 SET messages = messages + 1, last_active = excluded.last_active
            """,
            (tg_user_id, now()),
        )


def get_stats(tg_user_id: int) -> dict:
    row = get_conn().execute(
        "SELECT * FROM stats WHERE tg_user_id=?", (tg_user_id,)
    ).fetchone()
    if not row:
        return {"tg_user_id": tg_user_id, "messages": 0, "last_active": None}
    return dict(row)


def global_stats() -> dict:
    c = get_conn()
    total_users = c.execute("SELECT COUNT(*) AS x FROM users").fetchone()["x"]
    active = c.execute(
        "SELECT COUNT(*) AS x FROM users WHERE session_status='active'"
    ).fetchone()["x"]
    msgs = c.execute("SELECT COALESCE(SUM(messages), 0) AS x FROM stats").fetchone()["x"]
    pools = c.execute("SELECT COUNT(*) AS x FROM api_hashes WHERE enabled=1").fetchone()["x"]
    return {
        "users_total": total_users,
        "users_active": active,
        "messages_total": msgs,
        "api_hashes_enabled": pools,
    }
