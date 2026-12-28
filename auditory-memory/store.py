"""SQLite store for auditory memory: schema, FTS sync, lookups."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    aliases TEXT NOT NULL DEFAULT '',
    parent_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    aliases TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    source_path TEXT NOT NULL DEFAULT '',
    added_at REAL NOT NULL,
    recorded_at REAL,
    duration REAL NOT NULL DEFAULT 0,
    sample_rate INTEGER NOT NULL DEFAULT 0,
    channels INTEGER NOT NULL DEFAULT 0,
    caption TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    place_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    stage TEXT NOT NULL DEFAULT '',
    claimed_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    has_speech INTEGER,
    language TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    start REAL NOT NULL DEFAULT 0,
    end REAL NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    speaker_index INTEGER,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    UNIQUE(recording_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_segments_recording ON segments(recording_id);

CREATE TABLE IF NOT EXISTS speakers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    speaker_index INTEGER NOT NULL,
    embedding BLOB,
    dim INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    first_start REAL NOT NULL DEFAULT 0,
    score REAL,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    model TEXT NOT NULL DEFAULT '',
    UNIQUE(recording_id, speaker_index)
);
CREATE INDEX IF NOT EXISTS idx_speakers_person ON speakers(person_id);

CREATE TABLE IF NOT EXISTS recording_people (
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'manual',
    PRIMARY KEY (recording_id, person_id)
);

CREATE TABLE IF NOT EXISTS recording_tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    confidence REAL,
    source TEXT NOT NULL DEFAULT 'model',
    UNIQUE(recording_id, kind, value)
);
CREATE INDEX IF NOT EXISTS idx_recording_tags_kind_value ON recording_tags(kind, value);

CREATE TABLE IF NOT EXISTS pending_paths (
    path TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'seen',
    added_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scanned (
    path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS recording_embeddings (
    recording_id INTEGER PRIMARY KEY REFERENCES recordings(id) ON DELETE CASCADE,
    model TEXT NOT NULL DEFAULT '',
    dim INTEGER NOT NULL DEFAULT 0,
    vector BLOB NOT NULL,
    text_hash TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS recordings_fts USING fts5(
    caption, note, transcript, people, place, tags, sounds, tokenize='unicode61'
);
"""

SCHEMA_VERSION = "1"


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open the store, creating it if needed. WAL, foreign keys, busy timeout."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


# ── normalisation ────────────────────────────────────────────────────────────

def norm_token(value: object) -> str:
    return " ".join(str(value).strip().lower().split())


def alias_tokens(aliases: object) -> list[str]:
    return [norm_token(a) for a in str(aliases or "").split(",") if a.strip()]


# ── time ─────────────────────────────────────────────────────────────────────

def parse_time(value: object) -> float | None:
    """Epoch seconds from an epoch number, ISO date/time or 'YYYY-mm-dd HH:MM'."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            raise ValueError(f"unrecognised time: {value!r}")
    return dt.timestamp()


def fmt_time(ts: object) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def fmt_duration(seconds: object) -> str:
    """Compact length: '45s', '12m 30s', '1h 05m'."""
    try:
        total = int(round(float(seconds or 0)))
    except (TypeError, ValueError):
        return ""
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


# ── entity resolution ────────────────────────────────────────────────────────

def resolve_person(conn: sqlite3.Connection, name: str, *, create: bool = False) -> int | None:
    key = norm_token(name)
    if not key:
        return None
    for row in conn.execute("SELECT id, name, aliases FROM people"):
        if norm_token(row["name"]) == key or key in alias_tokens(row["aliases"]):
            return int(row["id"])
    if not create:
        return None
    cur = conn.execute("INSERT INTO people(name, created_at) VALUES (?, ?)", (str(name).strip(), _now()))
    return int(cur.lastrowid)


def resolve_place(
    conn: sqlite3.Connection,
    name: str,
    *,
    create: bool = False,
    parent_id: int | None = None,
    description: str = "",
    aliases: str = "",
) -> int | None:
    key = norm_token(name)
    if not key:
        return None
    for row in conn.execute("SELECT id, name, aliases FROM places"):
        if norm_token(row["name"]) == key or key in alias_tokens(row["aliases"]):
            return int(row["id"])
    if not create:
        return None
    cur = conn.execute(
        "INSERT INTO places(name, aliases, parent_id, description, created_at) VALUES (?, ?, ?, ?, ?)",
        (str(name).strip(), aliases, parent_id, description, _now()),
    )
    return int(cur.lastrowid)


def place_ids_for(conn: sqlite3.Connection, name: str) -> list[int]:
    """The place id for this name and every child place, recursively."""
    pid = resolve_place(conn, name, create=False)
    if pid is None:
        return []
    rows = conn.execute(
        "WITH RECURSIVE sub(id) AS ("
        "  SELECT ?"
        "  UNION SELECT p.id FROM places p JOIN sub ON p.parent_id = sub.id"
        ") SELECT id FROM sub",
        (pid,),
    ).fetchall()
    return [int(r["id"]) for r in rows]


def add_tag(
    conn: sqlite3.Connection,
    recording_id: int,
    kind: str,
    value: str,
    *,
    confidence: float | None = None,
    source: str = "model",
) -> None:
    value = norm_token(value)
    if not value:
        return
    conn.execute(
        "INSERT INTO recording_tags(recording_id, kind, value, confidence, source) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(recording_id, kind, value) DO UPDATE SET"
        " confidence=COALESCE(excluded.confidence, recording_tags.confidence), source=excluded.source",
        (recording_id, kind, value, confidence, source),
    )


def link_person(conn: sqlite3.Connection, recording_id: int, person_id: int, *, source: str = "manual") -> None:
    """Link a person to a recording; a manual link is never removed by speaker reassignment."""
    if source == "manual":
        conn.execute(
            "INSERT INTO recording_people(recording_id, person_id, source) VALUES (?, ?, 'manual')"
            " ON CONFLICT(recording_id, person_id) DO UPDATE SET source='manual'",
            (recording_id, person_id),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO recording_people(recording_id, person_id, source) VALUES (?, ?, 'voice')",
            (recording_id, person_id),
        )


def unlink_speaker_person(conn: sqlite3.Connection, recording_id: int, person_id: int) -> None:
    """After a speaker changes person: drop the old voice-derived link if no speaker supports it any more."""
    still = conn.execute(
        "SELECT 1 FROM speakers WHERE recording_id=? AND person_id=? LIMIT 1", (recording_id, person_id)
    ).fetchone()
    if still is None:
        conn.execute(
            "DELETE FROM recording_people WHERE recording_id=? AND person_id=? AND source='voice'",
            (recording_id, person_id),
        )


# ── FTS ──────────────────────────────────────────────────────────────────────

def rebuild_fts(conn: sqlite3.Connection, recording_id: int) -> None:
    """Refresh the one FTS row (rowid = recording id) from the recording's current fields."""
    row = conn.execute("SELECT id, caption, note, place_id FROM recordings WHERE id=?", (recording_id,)).fetchone()
    if row is None:
        return
    transcript = " ".join(
        r["text"] for r in conn.execute(
            "SELECT text FROM segments WHERE recording_id=? ORDER BY idx", (recording_id,)
        )
    )
    people_names = [
        r["name"] for r in conn.execute(
            "SELECT p.name FROM recording_people rp JOIN people p ON p.id = rp.person_id WHERE rp.recording_id=?",
            (recording_id,),
        )
    ]
    for r in conn.execute(
        "SELECT p.name FROM segments s JOIN people p ON p.id = s.person_id WHERE s.recording_id=? GROUP BY p.name",
        (recording_id,),
    ):
        if r["name"] not in people_names:
            people_names.append(r["name"])
    place = ""
    if row["place_id"] is not None:
        pr = conn.execute("SELECT name FROM places WHERE id=?", (row["place_id"],)).fetchone()
        place = pr["name"] if pr else ""
    tags = " ".join(
        r["value"] for r in conn.execute(
            "SELECT value FROM recording_tags WHERE recording_id=? AND kind='tag'", (recording_id,)
        )
    )
    sounds = " ".join(
        r["value"] for r in conn.execute(
            "SELECT value FROM recording_tags WHERE recording_id=? AND kind='sound'", (recording_id,)
        )
    )
    conn.execute("DELETE FROM recordings_fts WHERE rowid=?", (recording_id,))
    conn.execute(
        "INSERT INTO recordings_fts(rowid, caption, note, transcript, people, place, tags, sounds)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (recording_id, row["caption"] or "", row["note"] or "", transcript,
         " ".join(people_names), place, tags, sounds),
    )


def _now() -> float:
    import time
    return time.time()
