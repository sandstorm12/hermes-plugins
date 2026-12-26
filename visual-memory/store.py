"""SQLite store for visual memory: schema, FTS sync, lookups."""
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
    kind TEXT NOT NULL DEFAULT 'room',
    parent_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    lat REAL, lon REAL, radius_m REAL,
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

CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    thumb TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    source_path TEXT NOT NULL DEFAULT '',
    added_at REAL NOT NULL,
    taken_at REAL,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    caption TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    place_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    lat REAL, lon REAL,
    tag_state TEXT NOT NULL DEFAULT 'pending',
    tag_claimed_at REAL,
    tag_attempts INTEGER NOT NULL DEFAULT 0,
    tag_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS faces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    face_index INTEGER NOT NULL DEFAULT 0,
    bbox TEXT NOT NULL DEFAULT '[]',
    score REAL NOT NULL DEFAULT 0,
    embedding BLOB,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    model TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_faces_image ON faces(image_id);
CREATE INDEX IF NOT EXISTS idx_faces_person ON faces(person_id);

CREATE TABLE IF NOT EXISTS objects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    aliases TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS object_sightings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    object_id INTEGER NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    label TEXT NOT NULL DEFAULT '',
    where_text TEXT NOT NULL DEFAULT '',
    box TEXT NOT NULL DEFAULT '',
    confidence REAL,
    UNIQUE(image_id, object_id)
);
CREATE INDEX IF NOT EXISTS idx_sightings_object ON object_sightings(object_id);

CREATE TABLE IF NOT EXISTS image_tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    confidence REAL,
    source TEXT NOT NULL DEFAULT 'model',
    UNIQUE(image_id, kind, value)
);
CREATE INDEX IF NOT EXISTS idx_tags_kind_value ON image_tags(kind, value);

CREATE TABLE IF NOT EXISTS image_people (
    image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'manual',
    PRIMARY KEY (image_id, person_id)
);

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

CREATE TABLE IF NOT EXISTS image_embeddings (
    image_id INTEGER PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE,
    model TEXT NOT NULL DEFAULT '',
    dim INTEGER NOT NULL DEFAULT 0,
    vector BLOB NOT NULL,
    text_hash TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS images_fts USING fts5(
    caption, note, people, place, objects, tags, tokenize='unicode61'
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
    # Migration: image_people gained a source column ('manual' | 'face').
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(image_people)")}
    if "source" not in columns:
        conn.execute("ALTER TABLE image_people ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


# ── normalisation ────────────────────────────────────────────────────────────

def norm_token(value: object) -> str:
    return " ".join(str(value).strip().lower().split())


def norm_object(label: object) -> str:
    text = norm_token(label).strip(".,;:!?()[]{}\"'")
    return text


def alias_tokens(aliases: object) -> list[str]:
    return [norm_token(a) for a in str(aliases or "").split(",") if a.strip()]


def object_candidates(name: object) -> set[str]:
    """The name plus its naive singular/plural partner, for loose matching."""
    q = norm_object(name)
    out = {q}
    if not q:
        return out
    if q.endswith("ies") and len(q) > 3:
        out.add(q[:-3] + "y")
    elif q.endswith("s") and len(q) > 2:
        out.add(q[:-1])
    else:
        out.add(q + "s")
    return out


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
    kind: str = "other",
    parent_id: int | None = None,
    lat: float | None = None,
    lon: float | None = None,
    radius_m: float | None = None,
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
        "INSERT INTO places(name, aliases, kind, parent_id, lat, lon, radius_m, description, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (str(name).strip(), aliases, kind, parent_id, lat, lon, radius_m, description, _now()),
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


def object_ids_for(conn: sqlite3.Connection, label: str) -> list[int]:
    """Object rows whose name or alias matches the label (singular/plural tolerant)."""
    cands = object_candidates(label)
    if not any(cands):
        return []
    hits: list[int] = []
    for row in conn.execute("SELECT id, name, aliases FROM objects"):
        names = {norm_object(row["name"])} | set(alias_tokens(row["aliases"]))
        if names & cands:
            hits.append(int(row["id"]))
    return hits


def resolve_object(conn: sqlite3.Connection, label: str, *, create: bool = True) -> int | None:
    hits = object_ids_for(conn, label)
    if hits:
        return hits[0]
    if not create:
        return None
    base = norm_object(label)
    if not base:
        return None
    cur = conn.execute("INSERT INTO objects(name) VALUES (?)", (base,))
    return int(cur.lastrowid)


def remember_object(
    conn: sqlite3.Connection,
    image_id: int,
    label: str,
    where_text: str = "",
    box: object | None = None,
    confidence: float | None = None,
) -> int | None:
    """Record one object sighting; also keep a new label as an alias of a matched object."""
    base = norm_object(label)
    if not base:
        return None
    hits = object_ids_for(conn, base)
    if hits:
        object_id = hits[0]
        row = conn.execute("SELECT name, aliases FROM objects WHERE id=?", (object_id,)).fetchone()
        names = {norm_object(row["name"])} | set(alias_tokens(row["aliases"]))
        if base not in names and row["aliases"] == "":
            conn.execute("UPDATE objects SET aliases=? WHERE id=?", (base, object_id))
    else:
        cur = conn.execute("INSERT INTO objects(name) VALUES (?)", (base,))
        object_id = int(cur.lastrowid)
    import json as _json
    box_text = _json.dumps(box) if box else ""
    conn.execute(
        "INSERT INTO object_sightings(image_id, object_id, label, where_text, box, confidence)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(image_id, object_id) DO UPDATE SET"
        " label=excluded.label, where_text=excluded.where_text, box=excluded.box,"
        " confidence=excluded.confidence",
        (image_id, object_id, base, " ".join(str(where_text or "").split()), box_text, confidence),
    )
    return object_id


def add_tag(
    conn: sqlite3.Connection,
    image_id: int,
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
        "INSERT INTO image_tags(image_id, kind, value, confidence, source) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(image_id, kind, value) DO UPDATE SET"
        " confidence=COALESCE(excluded.confidence, image_tags.confidence), source=excluded.source",
        (image_id, kind, value, confidence, source),
    )


def link_person(conn: sqlite3.Connection, image_id: int, person_id: int, *, source: str = "manual") -> None:
    """Link a person to an image; a manual link is never removed by face reassignment."""
    if source == "manual":
        conn.execute(
            "INSERT INTO image_people(image_id, person_id, source) VALUES (?, ?, 'manual')"
            " ON CONFLICT(image_id, person_id) DO UPDATE SET source='manual'",
            (image_id, person_id),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO image_people(image_id, person_id, source) VALUES (?, ?, 'face')",
            (image_id, person_id),
        )


def unlink_face_person(conn: sqlite3.Connection, image_id: int, person_id: int) -> None:
    """After a face changes person: drop the old face-derived link if no face supports it any more."""
    still = conn.execute(
        "SELECT 1 FROM faces WHERE image_id=? AND person_id=? LIMIT 1", (image_id, person_id)
    ).fetchone()
    if still is None:
        conn.execute(
            "DELETE FROM image_people WHERE image_id=? AND person_id=? AND source='face'",
            (image_id, person_id),
        )


# ── FTS ──────────────────────────────────────────────────────────────────────

def rebuild_fts(conn: sqlite3.Connection, image_id: int) -> None:
    """Refresh the one FTS row (rowid = image id) from the image's current fields."""
    row = conn.execute("SELECT id, caption, note, place_id FROM images WHERE id=?", (image_id,)).fetchone()
    if row is None:
        return
    people = " ".join(
        r["name"] for r in conn.execute(
            "SELECT p.name FROM image_people ip JOIN people p ON p.id = ip.person_id WHERE ip.image_id=?",
            (image_id,),
        )
    )
    place = ""
    if row["place_id"] is not None:
        pr = conn.execute("SELECT name FROM places WHERE id=?", (row["place_id"],)).fetchone()
        place = pr["name"] if pr else ""
    objects = " ".join(
        " ".join(part for part in (r["label"], r["name"], r["where_text"]) if part)
        for r in conn.execute(
            "SELECT os.label AS label, o.name AS name, os.where_text AS where_text"
            " FROM object_sightings os JOIN objects o ON o.id = os.object_id WHERE os.image_id=?",
            (image_id,),
        )
    )
    tags = " ".join(
        r["value"] for r in conn.execute("SELECT value FROM image_tags WHERE image_id=?", (image_id,))
    )
    conn.execute("DELETE FROM images_fts WHERE rowid=?", (image_id,))
    conn.execute(
        "INSERT INTO images_fts(rowid, caption, note, people, place, objects, tags) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (image_id, row["caption"] or "", row["note"] or "", people, place, objects, tags),
    )


def _now() -> float:
    import time
    return time.time()
