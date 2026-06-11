"""
db.py — SQLite state so a restart loses nothing.

Two jobs:
  1. Dedupe — remember which email message ids we've already processed, so the
     poller never logs / drafts / sends for the same email twice.
  2. (Step 5) Idempotent sends — record when an email has been replied to, so a
     reply is never sent twice even across restarts.

Single-process, low-volume, local — a plain sqlite3 connection is plenty.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

DEFAULT_DB_PATH = "agent.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_messages (
    message_id  TEXT PRIMARY KEY,   -- Unipile email id (the dedupe key)
    subject     TEXT,
    sender      TEXT,
    category    TEXT,               -- HANDLE / ESCALATE / IGNORE (Step 3)
    first_seen  TEXT NOT NULL,      -- ISO-8601 UTC
    replied_at  TEXT                -- set once a reply is delivered (Step 5)
);

CREATE TABLE IF NOT EXISTS pending_drafts (
    draft_id           TEXT PRIMARY KEY,  -- the gate's draft id (callback_data)
    source_message_id  TEXT,              -- originating email (for idempotency)
    to_email           TEXT,
    to_name            TEXT,
    subject            TEXT,
    body               TEXT,
    reply_to           TEXT,              -- provider_id, so replies thread
    created_at         TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open (creating if needed) the state DB and ensure the schema exists."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")  # safer under unexpected exits
    conn.executescript(_SCHEMA)
    return conn


# --- Dedupe ---------------------------------------------------------------- #


def is_processed(conn: sqlite3.Connection, message_id: str) -> bool:
    cur = conn.execute(
        "SELECT 1 FROM processed_messages WHERE message_id = ?", (message_id,)
    )
    return cur.fetchone() is not None


def mark_processed(
    conn: sqlite3.Connection,
    message_id: str,
    subject: str | None = None,
    sender: str | None = None,
    category: str | None = None,
) -> None:
    """Record an email as seen. INSERT OR IGNORE keeps it idempotent."""
    conn.execute(
        "INSERT OR IGNORE INTO processed_messages "
        "(message_id, subject, sender, category, first_seen) VALUES (?, ?, ?, ?, ?)",
        (message_id, subject, sender, category, _now()),
    )
    conn.commit()


# --- Idempotent sends (used in Step 5) ------------------------------------- #


def has_replied(conn: sqlite3.Connection, message_id: str) -> bool:
    cur = conn.execute(
        "SELECT replied_at FROM processed_messages WHERE message_id = ?", (message_id,)
    )
    row = cur.fetchone()
    return bool(row and row["replied_at"])


def mark_replied(conn: sqlite3.Connection, message_id: str) -> None:
    conn.execute(
        "UPDATE processed_messages SET replied_at = ? WHERE message_id = ?",
        (_now(), message_id),
    )
    conn.commit()


# --- Pending drafts (survive a restart) ------------------------------------ #


def save_pending(
    conn: sqlite3.Connection,
    draft_id: str,
    source_message_id: str | None,
    to_email: str,
    to_name: str | None,
    subject: str,
    body: str,
    reply_to: str | None,
) -> None:
    """Persist a draft awaiting a decision. UPSERT so an Edit overwrites cleanly."""
    conn.execute(
        "INSERT OR REPLACE INTO pending_drafts "
        "(draft_id, source_message_id, to_email, to_name, subject, body, reply_to, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (draft_id, source_message_id, to_email, to_name, subject, body, reply_to, _now()),
    )
    conn.commit()


def delete_pending(conn: sqlite3.Connection, draft_id: str) -> None:
    conn.execute("DELETE FROM pending_drafts WHERE draft_id = ?", (draft_id,))
    conn.commit()


def load_pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """All drafts still awaiting a decision — reloaded into the gate on startup
    so the inline Send/Edit/Skip buttons keep working after a restart."""
    return conn.execute(
        "SELECT draft_id, source_message_id, to_email, to_name, subject, body, reply_to "
        "FROM pending_drafts"
    ).fetchall()
