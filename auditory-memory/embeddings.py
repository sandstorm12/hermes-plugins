"""Semantic search: optional text embeddings over transcript, caption, tags, people, place, sounds.

Off unless `embeddings: on`. Uses an OpenAI-compatible embeddings endpoint — by default a local
Ollama (`http://127.0.0.1:11434/v1/embeddings`, model `bge-m3`). Vectors are stored in
recording_embeddings and matched by cosine similarity; the word search (FTS5) keeps working
alongside and its hits come first.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.error
import urllib.request

from . import runtime, store

logger = logging.getLogger(__name__)
_MAX_VECTORS = 20       # candidates from the semantic pass
_FAIL_PAUSE_S = 300.0   # leave a dead endpoint alone for a while
_last_fail = 0.0


def _np():
    import numpy as np
    return np


def recording_text(conn, recording_id: int) -> str:
    """The text a recording is indexed by: caption, note, transcript, tags, sounds, people, place."""
    row = conn.execute("SELECT caption, note, place_id FROM recordings WHERE id=?", (recording_id,)).fetchone()
    if row is None:
        return ""
    parts = [row["caption"] or "", row["note"] or ""]
    parts.append(" ".join(
        r["text"] for r in conn.execute("SELECT text FROM segments WHERE recording_id=? ORDER BY idx", (recording_id,))
    ))
    parts += [
        r["value"] for r in conn.execute(
            "SELECT value FROM recording_tags WHERE recording_id=? ORDER BY id", (recording_id,)
        )
    ]
    parts += [
        r["name"] for r in conn.execute(
            "SELECT p.name AS name FROM recording_people rp JOIN people p ON p.id = rp.person_id"
            " WHERE rp.recording_id=?", (recording_id,)
        )
    ]
    if row["place_id"] is not None:
        pr = conn.execute("SELECT name FROM places WHERE id=?", (row["place_id"],)).fetchone()
        if pr:
            parts.append(pr["name"])
    return " ".join(" ".join(str(p).split()) for p in parts if p).strip()[:2000]


def _text_hash(text: str, model: str) -> str:
    return hashlib.sha1(f"{model}\n{text}".encode("utf-8", "replace")).hexdigest()


def embed_text(services, text: str):
    """One normalized embedding vector (numpy float32), or None when the endpoint is off/erroring."""
    global _last_fail
    settings = runtime.settings_of(services)
    if not settings.embeddings or not text.strip():
        return None
    now = time.time()
    if now - _last_fail < _FAIL_PAUSE_S:
        return None
    url, model = settings.embed_url, settings.embed_model
    body = json.dumps({"model": model, "input": text.strip()}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        vec = data["data"][0]["embedding"]
        np = _np()
        arr = np.asarray(vec, dtype=np.float32)
        n = float(np.linalg.norm(arr))
        if n <= 1e-12:
            return None
        return arr / n
    except Exception as exc:  # endpoint down / wrong model: back off, never break the caller
        _last_fail = now
        logger.debug("auditory-memory: embedding request failed: %s", exc)
        return None


def embed_pending(services, limit: int = 4) -> int:
    """Embed recordings whose stored vector is missing or stale (text or model changed)."""
    settings = runtime.settings_of(services)
    if not settings.embeddings:
        return 0
    conn = runtime.db(services)
    done = 0
    try:
        rows = conn.execute(
            "SELECT recordings.id AS id, e.model AS model, e.text_hash AS text_hash"
            " FROM recordings LEFT JOIN recording_embeddings e ON e.recording_id = recordings.id"
            " ORDER BY recordings.id"
        ).fetchall()
        for row in rows:
            if done >= limit:
                break
            text = recording_text(conn, int(row["id"]))
            if not text:
                continue
            digest = _text_hash(text, settings.embed_model)
            if row["model"] == settings.embed_model and row["text_hash"] == digest:
                continue
            vec = embed_text(services, text)
            if vec is None:
                break  # endpoint down or paused: try next tick
            with conn:
                conn.execute(
                    "INSERT INTO recording_embeddings(recording_id, model, dim, vector, text_hash, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(recording_id) DO UPDATE SET model=excluded.model, dim=excluded.dim,"
                    " vector=excluded.vector, text_hash=excluded.text_hash, updated_at=excluded.updated_at",
                    (int(row["id"]), settings.embed_model, int(vec.shape[0]), vec.tobytes(), digest, time.time()),
                )
            done += 1
        return done
    finally:
        conn.close()


def semantic_ids(services, query: str, limit: int = _MAX_VECTORS) -> list[int]:
    """Recording ids ranked by cosine similarity to the query, above embed_min_score."""
    settings = runtime.settings_of(services)
    if not settings.embeddings or not str(query).strip():
        return []
    qvec = embed_text(services, query)
    if qvec is None:
        return []
    conn = runtime.db(services)
    try:
        rows = conn.execute(
            "SELECT recording_id, vector FROM recording_embeddings WHERE model=?", (settings.embed_model,)
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    np = _np()
    scored: list[tuple[float, int]] = []
    for row in rows:
        try:
            vec = np.frombuffer(row["vector"], dtype=np.float32)
        except ValueError:
            continue
        if vec.shape != qvec.shape:
            continue
        score = float(np.dot(qvec, vec))
        if score >= settings.embed_min_score:
            scored.append((score, int(row["recording_id"])))
    scored.sort(reverse=True)
    return [recording_id for _score, recording_id in scored[:limit]]
