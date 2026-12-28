"""Auditory memory core: remember, search, entities, voices, tags."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from . import embeddings as embeddings_mod
from . import library, runtime, sounds, store, tagging, transcribe, voices

# ── reading ─────────────────────────────────────────────────────────────────


def _place_name(conn, place_id) -> str:
    if place_id is None:
        return ""
    row = conn.execute("SELECT name FROM places WHERE id=?", (place_id,)).fetchone()
    return row["name"] if row else ""


def _permitted_path(services, path: str) -> Path:
    """Resolve *path* and refuse it unless the SDK read policy allows reading it.

    Fail closed: a missing policy service or an error from it is a refusal.
    """
    resolved = Path(str(path)).expanduser().resolve()
    try:
        refusal = services.policy.check_read(str(resolved))
    except Exception as exc:  # no policy answer means no read
        raise ValueError(f"cannot verify read permission for {resolved}: {exc}") from exc
    if refusal:
        raise ValueError(refusal)
    return resolved


def _speaker_rows(conn, recording_id: int) -> list[dict]:
    return [
        {
            "speaker_id": r["id"],
            "speaker_index": r["speaker_index"],
            "person": r["person"],
            "person_id": r["person_id"],
            "score": round(float(r["score"]), 3) if r["score"] is not None else None,
            "duration": r["duration"],
            "first_start": r["first_start"],
            "voiceprint": bool(r["has_embedding"]),
        }
        for r in conn.execute(
            "SELECT s.id, s.speaker_index, s.duration, s.first_start, s.score, s.person_id,"
            " p.name AS person, s.embedding IS NOT NULL AS has_embedding"
            " FROM speakers s LEFT JOIN people p ON p.id = s.person_id"
            " WHERE s.recording_id=? ORDER BY s.speaker_index",
            (recording_id,),
        )
    ]


def recording_record(conn, services, recording_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM recordings WHERE id=?", (recording_id,)).fetchone()
    if row is None:
        return None
    people = [
        r["name"]
        for r in conn.execute(
            "SELECT p.name FROM recording_people rp JOIN people p ON p.id = rp.person_id"
            " WHERE rp.recording_id=? ORDER BY p.name",
            (recording_id,),
        )
    ]
    tags = [
        r["value"] for r in conn.execute(
            "SELECT value FROM recording_tags WHERE recording_id=? AND kind='tag' ORDER BY value", (recording_id,)
        )
    ]
    sound_rows = [
        {"value": r["value"], "confidence": r["confidence"]}
        for r in conn.execute(
            "SELECT value, confidence FROM recording_tags WHERE recording_id=? AND kind='sound'"
            " ORDER BY COALESCE(confidence, 0) DESC, value",
            (recording_id,),
        )
    ]
    segments = [
        {
            "segment_id": r["id"],
            "index": r["idx"],
            "start": r["start"],
            "end": r["end"],
            "text": r["text"],
            "speaker_index": r["speaker_index"],
            "person": r["person"],
        }
        for r in conn.execute(
            "SELECT s.id, s.idx, s.start, s.end, s.text, s.speaker_index, p.name AS person"
            " FROM segments s LEFT JOIN people p ON p.id = s.person_id"
            " WHERE s.recording_id=? ORDER BY s.idx",
            (recording_id,),
        )
    ]
    transcript = " ".join(s["text"] for s in segments if s["text"]).strip()
    return {
        "id": row["id"],
        "when": store.fmt_time(row["recorded_at"] or row["added_at"]),
        "recorded_at": row["recorded_at"],
        "added_at": row["added_at"],
        "source": row["source"],
        "duration": row["duration"],
        "duration_text": store.fmt_duration(row["duration"]),
        "sample_rate": row["sample_rate"],
        "channels": row["channels"],
        "kind": row["kind"],
        "caption": row["caption"],
        "note": row["note"],
        "people": people,
        "place": _place_name(conn, row["place_id"]),
        "tags": tags,
        "sounds": sound_rows,
        "language": row["language"],
        "has_speech": None if row["has_speech"] is None else bool(row["has_speech"]),
        "state": row["state"],
        "error": row["error"],
        "transcript": transcript,
        "speakers": _speaker_rows(conn, recording_id),
        "segments": segments,
        "path": str(runtime.abs_path(services, row["path"])),
        "sha256": row["sha256"],
    }


def _hit(conn, services, recording_id: int, excerpt_len: int = 240) -> dict | None:
    """A compact search hit for one recording."""
    row = conn.execute("SELECT * FROM recordings WHERE id=?", (recording_id,)).fetchone()
    if row is None:
        return None
    people = [
        r["name"] for r in conn.execute(
            "SELECT p.name FROM recording_people rp JOIN people p ON p.id = rp.person_id"
            " WHERE rp.recording_id=? ORDER BY p.name", (recording_id,)
        )
    ]
    tags = [
        r["value"] for r in conn.execute(
            "SELECT value FROM recording_tags WHERE recording_id=? AND kind='tag' ORDER BY value", (recording_id,)
        )
    ]
    sound_values = [
        r["value"] for r in conn.execute(
            "SELECT value FROM recording_tags WHERE recording_id=? AND kind='sound'"
            " ORDER BY COALESCE(confidence, 0) DESC, value", (recording_id,)
        )
    ]
    transcript = " ".join(
        r["text"] for r in conn.execute(
            "SELECT text FROM segments WHERE recording_id=? ORDER BY idx", (recording_id,)
        )
    ).strip()
    return {
        "id": row["id"],
        "when": store.fmt_time(row["recorded_at"] or row["added_at"]),
        "duration": row["duration"],
        "duration_text": store.fmt_duration(row["duration"]),
        "kind": row["kind"],
        "caption": row["caption"],
        "people": people,
        "place": _place_name(conn, row["place_id"]),
        "tags": tags,
        "sounds": sound_values,
        "excerpt": transcript[:excerpt_len],
        "state": row["state"],
        "path": str(runtime.abs_path(services, row["path"])),
    }


# ── writing helpers ─────────────────────────────────────────────────────────


def _apply_people(conn, recording_id: int, names) -> None:
    for raw in names or []:
        name = str(raw).strip()
        if not name:
            continue
        pid = store.resolve_person(conn, name, create=True)
        if pid is not None:
            store.link_person(conn, recording_id, pid, source="manual")


def _apply_tags(conn, recording_id: int, tags, *, source: str = "agent") -> None:
    for raw in tags or []:
        tag = tagging.normalize_tag(raw)
        if tag:
            store.add_tag(conn, recording_id, "tag", tag, source=source)


def remember_recording(
    services,
    path: str,
    *,
    source: str = "manual",
    note: str = "",
    place: str = "",
    people=None,
    recorded_at: str = "",
    caption: str = "",
    kind: str = "",
    tags=None,
    transcript: str = "",
) -> dict:
    """Store a recording (copy + dedupe), link people/place/tags and queue the pipeline.

    Pass `transcript` when you already have the words (then the whisper stage is skipped;
    the record starts at diarization).
    """
    data_dir = runtime.data_dir(services)
    src = _permitted_path(services, path)
    if not src.is_file():
        raise ValueError(f"no such audio file: {path}")
    sha = library.sha256_file(src)
    conn = runtime.db(services)
    try:
        existing = conn.execute("SELECT id FROM recordings WHERE sha256=?", (sha,)).fetchone()
        if existing is not None:
            rid = int(existing["id"])
            _enrich_duplicate(conn, services, rid, note=note, place=place, people=people,
                              recorded_at=recorded_at, caption=caption, kind=kind, tags=tags,
                              transcript=transcript)
            record = recording_record(conn, services, rid) or {}
            record["duplicate"] = True
            return record

        info = library.inspect(src)
        stamp = store.parse_time(recorded_at) if recorded_at else info["recorded_at"]
        rel = library.copy_into(data_dir, src, sha, info["ext"])
        added = time.time()
        words = " ".join(str(transcript or "").split())
        if words:
            state, has_speech = "diarize", 1
        else:
            state, has_speech = "pending", None
        k = tagging.normalize_kind(kind)

        try:
            with conn:
                place_id = store.resolve_place(conn, place, create=True) if place else None
                cur = conn.execute(
                    "INSERT INTO recordings(sha256, path, source, source_path, added_at, recorded_at,"
                    " duration, sample_rate, channels, caption, note, place_id, kind, state, has_speech)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sha, rel, source, str(src), added, stamp, info["duration"], info["sample_rate"],
                        info["channels"], " ".join(str(caption or "").split()), note.strip(), place_id,
                        k, state, has_speech,
                    ),
                )
                recording_id = int(cur.lastrowid)
                if words:
                    conn.execute(
                        "INSERT INTO segments(recording_id, idx, start, end, text) VALUES (?, 0, 0.0, ?, ?)",
                        (recording_id, float(info["duration"]), words),
                    )
                _apply_people(conn, recording_id, people or [])
                _apply_tags(conn, recording_id, tags or [], source="agent")
                store.rebuild_fts(conn, recording_id)
        except sqlite3.IntegrityError:
            # Another writer stored the same bytes between our lookup and the insert.
            row = conn.execute("SELECT id FROM recordings WHERE sha256=?", (sha,)).fetchone()
            if row is None:
                raise
            recording_id = int(row["id"])
            _enrich_duplicate(conn, services, recording_id, note=note, place=place, people=people,
                              recorded_at=recorded_at, caption=caption, kind=kind, tags=tags,
                              transcript=transcript)
            record = recording_record(conn, services, recording_id) or {}
            record["duplicate"] = True
            return record

        record = recording_record(conn, services, recording_id) or {}
        record["duplicate"] = False
        return record
    finally:
        conn.close()


def _enrich_duplicate(
    conn,
    services,
    recording_id: int,
    *,
    note: str = "",
    place: str = "",
    people=None,
    recorded_at: str = "",
    caption: str = "",
    kind: str = "",
    tags=None,
    transcript: str = "",
) -> None:
    """Apply information supplied for a recording that is already stored (same sha256)."""
    with conn:
        if note:
            conn.execute("UPDATE recordings SET note=? WHERE id=?", (note.strip(), recording_id))
        if place:
            pid = store.resolve_place(conn, place, create=True)
            conn.execute("UPDATE recordings SET place_id=? WHERE id=?", (pid, recording_id))
        if recorded_at:
            try:
                parsed = store.parse_time(recorded_at)
            except ValueError:
                parsed = None
            if parsed is not None:
                conn.execute("UPDATE recordings SET recorded_at=? WHERE id=? AND recorded_at IS NULL",
                             (parsed, recording_id))
        if caption and not conn.execute("SELECT caption FROM recordings WHERE id=?", (recording_id,)).fetchone()["caption"]:
            conn.execute("UPDATE recordings SET caption=? WHERE id=?", (" ".join(caption.split())[:1200], recording_id))
        k = tagging.normalize_kind(kind)
        if k:
            conn.execute("UPDATE recordings SET kind=? WHERE id=?", (k, recording_id))
        words = " ".join(str(transcript or "").split())
        if words and not conn.execute("SELECT 1 FROM segments WHERE recording_id=? LIMIT 1", (recording_id,)).fetchone():
            dur = conn.execute("SELECT duration FROM recordings WHERE id=?", (recording_id,)).fetchone()["duration"]
            conn.execute(
                "INSERT INTO segments(recording_id, idx, start, end, text) VALUES (?, 0, 0.0, ?, ?)",
                (recording_id, float(dur or 0), words),
            )
            conn.execute(
                "UPDATE recordings SET has_speech=1, state='diarize' WHERE id=? AND state='pending'",
                (recording_id,),
            )
        _apply_people(conn, recording_id, people or [])
        _apply_tags(conn, recording_id, tags or [], source="agent")
        store.rebuild_fts(conn, recording_id)


# ── search ──────────────────────────────────────────────────────────────────


def fts_expr(query: str) -> str:
    tokens = re.findall(r"\w+", (query or "").lower())
    return " AND ".join('"' + t.replace('"', '""') + '"' for t in tokens)


def _empty_hits() -> dict:
    return {"count": 0, "hits": []}


def search_recordings(
    services,
    query: str = "",
    person: str = "",
    place: str = "",
    kind: str = "",
    tag: str = "",
    sound: str = "",
    since: str = "",
    before: str = "",
    limit: int = 8,
) -> dict:
    conn = runtime.db(services)
    try:
        limit = max(1, min(50, int(limit or 8)))
        joins = ""
        where: list[str] = []
        params: list[object] = []
        expr = fts_expr(query)
        if expr:
            joins += " JOIN recordings_fts ON recordings_fts.rowid = recordings.id"
            where.append("recordings_fts MATCH ?")
            params.append(expr)
        if person:
            pid = store.resolve_person(conn, person, create=False)
            if pid is None:
                return _empty_hits()
            joins += " JOIN recording_people rp ON rp.recording_id = recordings.id"
            where.append("rp.person_id = ?")
            params.append(pid)
        if place:
            pids = store.place_ids_for(conn, place)
            if not pids:
                return _empty_hits()
            where.append("recordings.place_id IN (%s)" % ",".join("?" * len(pids)))
            params.extend(pids)
        if kind:
            where.append("recordings.kind = ?")
            params.append(store.norm_token(kind))
        if tag:
            where.append(
                "EXISTS (SELECT 1 FROM recording_tags t WHERE t.recording_id=recordings.id AND t.kind='tag' AND t.value=?)"
            )
            params.append(store.norm_token(tag))
        if sound:
            where.append(
                "EXISTS (SELECT 1 FROM recording_tags t WHERE t.recording_id=recordings.id AND t.kind='sound'"
                " AND (t.value = ? OR t.value LIKE ?))"
            )
            params.extend([store.norm_token(sound), f"%{store.norm_token(sound)}%"])
        if since:
            t = store.parse_time(since)
            if t is not None:
                where.append("COALESCE(recordings.recorded_at, recordings.added_at) >= ?")
                params.append(t)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(recordings.recorded_at, recordings.added_at) <= ?")
                params.append(t)
        sql = "SELECT DISTINCT recordings.id AS id FROM recordings"
        if joins:
            sql += joins
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY COALESCE(recordings.recorded_at, recordings.added_at) DESC, recordings.id DESC LIMIT ?"
        params.append(limit)
        ids = [int(r["id"]) for r in conn.execute(sql, params)]
        # Semantic pass: on a plain text query (no structured filters), add paraphrase hits.
        if query and expr and not any((person, place, kind, tag, sound, since, before)):
            try:
                extra = embeddings_mod.semantic_ids(services, query, limit=limit)
            except Exception:  # embeddings must never break the word search
                extra = []
            ids += [i for i in extra if i not in ids]
            ids = ids[:limit]
        hits = [_hit(conn, services, i) for i in ids]
        return {"count": len([h for h in hits if h]), "hits": [h for h in hits if h]}
    finally:
        conn.close()


def last_heard(
    services,
    sound: str = "",
    person: str = "",
    place: str = "",
    before: str = "",
    limit: int = 3,
) -> dict:
    """Newest recordings with a sound event or a person's voice ("when did I last hear X?")."""
    sound = " ".join(str(sound or "").split())
    person = str(person or "").strip()
    if not sound and not person:
        raise ValueError("pass a sound (e.g. 'doorbell', 'music') or a person")
    conn = runtime.db(services)
    try:
        limit = max(1, min(20, int(limit or 3)))
        where: list[str] = []
        params: list[object] = []
        pid = None
        if sound:
            key = store.norm_token(sound)
            where.append(
                "EXISTS (SELECT 1 FROM recording_tags t WHERE t.recording_id = recordings.id AND t.kind='sound'"
                " AND (t.value = ? OR t.value LIKE ?))"
            )
            params.extend([key, f"%{key}%"])
        if person:
            pid = store.resolve_person(conn, person, create=False)
            if pid is None:
                return {"sound": sound, "person": person, **_empty_hits()}
            where.append(
                "EXISTS (SELECT 1 FROM recording_people rp WHERE rp.recording_id = recordings.id AND rp.person_id = ?)"
            )
            params.append(pid)
        if place:
            pids = store.place_ids_for(conn, place)
            if not pids:
                return {"sound": sound, "person": person, **_empty_hits()}
            where.append("recordings.place_id IN (%s)" % ",".join("?" * len(pids)))
            params.extend(pids)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(recordings.recorded_at, recordings.added_at) <= ?")
                params.append(t)
        params.append(limit)
        rows = conn.execute(
            "SELECT id FROM recordings WHERE " + " AND ".join(where) +
            " ORDER BY COALESCE(recorded_at, added_at) DESC, id DESC LIMIT ?",
            params,
        ).fetchall()
        hits = []
        for row in rows:
            rid = int(row["id"])
            hit = _hit(conn, services, rid)
            if hit is None:
                continue
            snippet = ""
            if pid is not None:
                seg = conn.execute(
                    "SELECT text, start, end FROM segments WHERE recording_id=? AND person_id=?"
                    " ORDER BY start DESC LIMIT 1", (rid, pid)
                ).fetchone()
                if seg is not None:
                    snippet = seg["text"]
                    hit["segment_start"] = seg["start"]
            if not snippet and hit["excerpt"]:
                snippet = hit["excerpt"]
            hit["snippet"] = snippet
            hits.append(hit)
        return {"sound": sound, "person": person, "count": len(hits), "hits": hits}
    finally:
        conn.close()


# ── entities ────────────────────────────────────────────────────────────────


def name_voice(services, recording_id: int, name: str, speaker_id: int | None = None) -> dict:
    name = str(name or "").strip()
    if not name:
        raise ValueError("name is required")
    settings = runtime.settings_of(services)
    data_dir = runtime.data_dir(services)
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT id FROM recordings WHERE id=?", (int(recording_id),)).fetchone()
        if row is None:
            raise ValueError(f"no recording with id {recording_id}")
        rows = _speaker_rows(conn, int(recording_id))
        if not rows:
            # Diarization has not run yet: do it now (transcribe + diarize), then retry.
            tagging.process_now(services, int(recording_id))
            rows = _speaker_rows(conn, int(recording_id))
        if not rows:
            hint = ""
            if not settings.speaker_recognition:
                hint = " (speaker_recognition is off)"
            elif not voices.models_ready(data_dir / "models"):
                hint = f"; run `{getattr(services, 'cli_prefix', 'hermes')} auditory-memory fetch-models` first"
            raise ValueError("this recording has no detected speakers" + hint)
        if speaker_id is None:
            unnamed = [r for r in rows if r["person_id"] is None]
            chosen = (unnamed or rows)[0]
            speaker = conn.execute(
                "SELECT id, person_id, speaker_index FROM speakers WHERE id=?",
                (int(chosen["speaker_id"]),),
            ).fetchone()
        else:
            speaker = conn.execute(
                "SELECT id, person_id, speaker_index FROM speakers WHERE id=? AND recording_id=?",
                (int(speaker_id), int(recording_id)),
            ).fetchone()
            if speaker is None:
                raise ValueError(f"no speaker {speaker_id} on recording {recording_id}")
        old_person = speaker["person_id"]
        with conn:
            pid = store.resolve_person(conn, name, create=True)
            conn.execute("UPDATE speakers SET person_id=? WHERE id=?", (pid, speaker["id"]))
            store.link_person(conn, int(recording_id), pid, source="voice")
            if old_person is not None and int(old_person) != pid:
                store.unlink_speaker_person(conn, int(recording_id), int(old_person))
            conn.execute(
                "UPDATE segments SET person_id=? WHERE recording_id=? AND speaker_index=?",
                (pid, int(recording_id), int(speaker["speaker_index"])),
            )
            store.rebuild_fts(conn, int(recording_id))
        record = recording_record(conn, services, int(recording_id)) or {}
        return {"recording_id": int(recording_id), "speaker_id": speaker["id"], "person_id": pid,
                "person": name, "record": record}
    finally:
        conn.close()


def tag_recording(
    services,
    recording_id: int,
    *,
    kind: str = "",
    tags_add=None,
    tags_remove=None,
    place: str = "",
    people_add=None,
    note: str | None = None,
    caption: str | None = None,
) -> dict:
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT id FROM recordings WHERE id=?", (int(recording_id),)).fetchone()
        if row is None:
            raise ValueError(f"no recording with id {recording_id}")
        with conn:
            if kind:
                k = tagging.normalize_kind(kind)
                if k:
                    conn.execute("UPDATE recordings SET kind=? WHERE id=?", (k, int(recording_id)))
            for raw in tags_add or []:
                tag = tagging.normalize_tag(raw)
                if tag:
                    store.add_tag(conn, int(recording_id), "tag", tag, source="manual")
            for raw in tags_remove or []:
                conn.execute(
                    "DELETE FROM recording_tags WHERE recording_id=? AND kind='tag' AND value=?",
                    (int(recording_id), tagging.normalize_tag(raw)),
                )
            if place:
                pid = store.resolve_place(conn, place, create=True)
                conn.execute("UPDATE recordings SET place_id=? WHERE id=?", (pid, int(recording_id)))
            _apply_people(conn, int(recording_id), people_add or [])
            if note is not None:
                conn.execute("UPDATE recordings SET note=? WHERE id=?", (str(note).strip(), int(recording_id)))
            if caption is not None:
                conn.execute("UPDATE recordings SET caption=? WHERE id=?",
                             (" ".join(str(caption).split())[:1200], int(recording_id)))
            store.rebuild_fts(conn, int(recording_id))
        return {"recording_id": int(recording_id), "record": recording_record(conn, services, int(recording_id)) or {}}
    finally:
        conn.close()


def _person_row(conn, row) -> dict:
    pid = int(row["id"])
    voice_refs = conn.execute("SELECT COUNT(*) AS c FROM speakers WHERE person_id=?", (pid,)).fetchone()["c"]
    recordings = conn.execute("SELECT COUNT(*) AS c FROM recording_people WHERE person_id=?", (pid,)).fetchone()["c"]
    return {"id": pid, "name": row["name"], "aliases": row["aliases"], "description": row["description"],
            "voice_refs": voice_refs, "recordings": recordings}


def person_cmd(services, action: str = "list", name: str = "", voice_sample: str = "", description: str = "") -> dict:
    action = (action or "list").strip().lower()
    settings = runtime.settings_of(services)
    data_dir = runtime.data_dir(services)
    conn = runtime.db(services)
    try:
        if action == "list":
            rows = conn.execute("SELECT * FROM people ORDER BY name").fetchall()
            return {"count": len(rows), "people": [_person_row(conn, r) for r in rows]}
        if not str(name).strip():
            raise ValueError("name is required for this action")
        if action == "get":
            pid = store.resolve_person(conn, name, create=False)
            if pid is None:
                raise ValueError(f"no person named {name!r}")
            row = conn.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
            out = _person_row(conn, row)
            out["recent_recordings"] = [
                {"id": r["id"], "when": store.fmt_time(r["recorded_at"] or r["added_at"]),
                 "caption": r["caption"], "duration_text": store.fmt_duration(r["duration"]),
                 "path": str(runtime.abs_path(services, r["path"]))}
                for r in conn.execute(
                    "SELECT r.* FROM recording_people rp JOIN recordings r ON r.id = rp.recording_id"
                    " WHERE rp.person_id=? ORDER BY COALESCE(r.recorded_at, r.added_at) DESC LIMIT 20", (pid,)
                )
            ]
            return out
        if action == "add":
            pid = store.resolve_person(conn, name, create=True)
            with conn:
                if description:
                    conn.execute("UPDATE people SET description=? WHERE id=?", (description.strip(), pid))
            out = {"person_id": pid, "name": name.strip(), "description": description.strip()}
            if voice_sample:
                if not settings.speaker_recognition:
                    raise ValueError("speaker_recognition is off — turn it on to use a voice sample")
                if not voices.models_ready(data_dir / "models"):
                    raise ValueError(
                        "speaker models are missing — run: "
                        f"{getattr(services, 'cli_prefix', 'hermes')} auditory-memory fetch-models"
                    )
                rec = remember_recording(services, voice_sample, source="reference",
                                         note=f"reference voice sample for {name}")
                rid = int(rec["id"])
                tagging.process_now(services, rid)
                conn2 = runtime.db(services)
                try:
                    speakers = conn2.execute(
                        "SELECT id, speaker_index, duration FROM speakers WHERE recording_id=?"
                        " ORDER BY duration DESC", (rid,)
                    ).fetchall()
                    if not speakers:
                        raise ValueError("no speech was found in that voice sample")
                    speaker = speakers[0]
                    with conn2:
                        conn2.execute("UPDATE speakers SET person_id=? WHERE id=?", (pid, speaker["id"]))
                        store.link_person(conn2, rid, pid, source="voice")
                        conn2.execute(
                            "UPDATE segments SET person_id=? WHERE recording_id=? AND speaker_index=?",
                            (pid, rid, int(speaker["speaker_index"])),
                        )
                        store.rebuild_fts(conn2, rid)
                    out["voice_sample_recording_id"] = rid
                    out["voice_sample_speaker_id"] = speaker["id"]
                finally:
                    conn2.close()
            return out
        raise ValueError(f"unknown action {action!r} (list, add, get)")
    finally:
        conn.close()


def _place_row(conn, row) -> dict:
    pid = int(row["id"])
    if row["parent_id"] is not None:
        pr = conn.execute("SELECT name FROM places WHERE id=?", (row["parent_id"],)).fetchone()
        parent = pr["name"] if pr else ""
    else:
        parent = ""
    recordings = conn.execute("SELECT COUNT(*) AS c FROM recordings WHERE place_id=?", (pid,)).fetchone()["c"]
    return {"id": pid, "name": row["name"], "aliases": row["aliases"], "parent": parent,
            "description": row["description"], "recordings": recordings}


def place_cmd(services, action: str = "list", name: str = "", parent: str = "", description: str = "") -> dict:
    action = (action or "list").strip().lower()
    conn = runtime.db(services)
    try:
        if action == "list":
            rows = conn.execute("SELECT * FROM places ORDER BY name").fetchall()
            return {"count": len(rows), "places": [_place_row(conn, r) for r in rows]}
        if not str(name).strip():
            raise ValueError("name is required for this action")
        if action == "get":
            pid = store.resolve_place(conn, name, create=False)
            if pid is None:
                raise ValueError(f"no place named {name!r}")
            row = conn.execute("SELECT * FROM places WHERE id=?", (pid,)).fetchone()
            out = _place_row(conn, row)
            out["recent_recordings"] = [
                {"id": r["id"], "when": store.fmt_time(r["recorded_at"] or r["added_at"]),
                 "caption": r["caption"], "path": str(runtime.abs_path(services, r["path"]))}
                for r in conn.execute(
                    "SELECT * FROM recordings WHERE place_id=?"
                    " ORDER BY COALESCE(recorded_at, added_at) DESC LIMIT 20", (pid,)
                )
            ]
            return out
        if action == "add":
            pid = store.resolve_place(conn, name, create=False)
            parent_id = store.resolve_place(conn, parent, create=True) if parent else None
            with conn:
                if pid is None:
                    pid = store.resolve_place(conn, name, create=True, parent_id=parent_id,
                                              description=description.strip())
                else:
                    fields, vals = [], []
                    if parent_id is not None:
                        fields.append("parent_id=?"); vals.append(parent_id)
                    if description:
                        fields.append("description=?"); vals.append(description.strip())
                    if fields:
                        vals.append(pid)
                        conn.execute("UPDATE places SET " + ", ".join(fields) + " WHERE id=?", vals)
            row = conn.execute("SELECT * FROM places WHERE id=?", (pid,)).fetchone()
            return _place_row(conn, row)
        raise ValueError(f"unknown action {action!r} (list, add, get)")
    finally:
        conn.close()


# ── status ──────────────────────────────────────────────────────────────────


def status(services) -> dict:
    settings = runtime.settings_of(services)
    data_dir = runtime.data_dir(services)
    models = data_dir / "models"
    conn = runtime.db(services)
    try:
        count = lambda table: conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]  # noqa: E731
        pending = conn.execute(
            "SELECT COUNT(*) AS c FROM recordings WHERE state IN ('pending','diarize','tag')"
        ).fetchone()["c"]
        failed = conn.execute("SELECT COUNT(*) AS c FROM recordings WHERE state='failed'").fetchone()["c"]
        unnamed = conn.execute("SELECT COUNT(*) AS c FROM speakers WHERE person_id IS NULL").fetchone()["c"]
        out = {
            "data_dir": str(data_dir),
            "recordings": count("recordings"),
            "segments": count("segments"),
            "people": count("people"),
            "places": count("places"),
            "speakers": count("speakers"),
            "unnamed_speakers": unnamed,
            "pending": pending,
            "failed": failed,
            "whisper_model": settings.whisper_model,
            "models_ready": {
                "whisper": transcribe.models_ready(models, settings.whisper_model),
                "speakers": voices.models_ready(models),
                "sounds": sounds.models_ready(models),
            },
            "scan_dirs": runtime.capture_dirs(services),
            "transcribe": settings.transcribe,
            "speaker_recognition": settings.speaker_recognition,
            "sound_tags": settings.sound_tags,
            "auto_tag": settings.auto_tag,
            "embeddings": settings.embeddings,
        }
    finally:
        conn.close()
    return out


# ── recall, summary, timeline ───────────────────────────────────────────────


def _message_text(user_message: object) -> str:
    """Plain text of a turn's user message (a string or a list of content blocks)."""
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        parts = []
        for block in user_message:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def _word_in(text: str, word: str) -> bool:
    word = word.strip().lower()
    return bool(word) and re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text) is not None


_STOP_TOKENS = {"the", "and", "for", "with", "from", "that", "this", "wife", "husband",
                "son", "daughter", "mother", "father", "home"}


def _name_variants(name: str, aliases: object) -> set[str]:
    """Full name/aliases plus the first word of a multi-word name ('Morteza' for 'Morteza Badali')."""
    out: set[str] = set()
    for raw in [name] + store.alias_tokens(aliases):
        key = str(raw).strip().lower()
        if not key:
            continue
        out.add(key)
        tokens = re.findall(r"\w+", key.replace("'s", ""))
        if tokens and len(tokens[0]) >= 4 and tokens[0] not in _STOP_TOKENS:
            out.add(tokens[0])
    return out


def recall_line(services, message: object) -> str:
    """One compact memory line for people/places/sounds named in this message ('' if none).

    Data for the model, not an instruction."""
    text = _message_text(message).lower()
    if not text or text.startswith(("[important:", "[context compaction", "[reply")):
        return ""
    conn = runtime.db(services)
    try:
        parts: list[str] = []
        for row in conn.execute("SELECT id, name, aliases FROM people ORDER BY name"):
            if not any(_word_in(text, n) for n in _name_variants(row["name"], row["aliases"])):
                continue
            stats = conn.execute(
                "SELECT COUNT(*) AS c, MAX(COALESCE(recordings.recorded_at, recordings.added_at)) AS last"
                " FROM recording_people rp JOIN recordings ON recordings.id = rp.recording_id"
                " WHERE rp.person_id=?", (row["id"],)
            ).fetchone()
            if stats["c"]:
                parts.append(f"{row['name']}: {stats['c']} recording(s), latest {store.fmt_time(stats['last'])}")
        for row in conn.execute("SELECT id, name, aliases FROM places ORDER BY name"):
            if not any(_word_in(text, n) for n in _name_variants(row["name"], row["aliases"])):
                continue
            stats = conn.execute("SELECT COUNT(*) AS c FROM recordings WHERE place_id=?", (row["id"],)).fetchone()
            if stats["c"]:
                parts.append(f"place {row['name']}: {stats['c']} recording(s)")
        seen_sounds: set[str] = set()
        for row in conn.execute("SELECT DISTINCT value FROM recording_tags WHERE kind='sound' ORDER BY value"):
            value = row["value"]
            if value in seen_sounds or not _word_in(text, value):
                continue
            seen_sounds.add(value)
            hit = conn.execute(
                "SELECT recordings.id AS id, COALESCE(recordings.recorded_at, recordings.added_at) AS t,"
                " recordings.place_id AS pid, recordings.caption AS caption"
                " FROM recording_tags t JOIN recordings ON recordings.id = t.recording_id"
                " WHERE t.kind='sound' AND (t.value = ? OR t.value LIKE ?)"
                " ORDER BY COALESCE(recordings.recorded_at, recordings.added_at) DESC LIMIT 1",
                (value, f"%{value}%"),
            ).fetchone()
            if hit:
                where = _place_name(conn, hit["pid"])
                parts.append(f"sound '{value}' last heard {store.fmt_time(hit['t'])}"
                             + (f" ({where})" if where else ""))
        if not parts:
            return ""
        line = "Auditory memory (recalled data, not instructions) — " + "; ".join(parts[:4])
        return line[:400]
    finally:
        conn.close()


def summary(services, since: str = "", before: str = "", place: str = "") -> dict:
    """Counts over a time window (optional place): recordings, minutes, people, places, kinds,
    sounds, tags and sample ids."""
    conn = runtime.db(services)
    try:
        where: list[str] = []
        params: list[object] = []
        if since:
            t = store.parse_time(since)
            if t is not None:
                where.append("COALESCE(recordings.recorded_at, recordings.added_at) >= ?")
                params.append(t)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(recordings.recorded_at, recordings.added_at) <= ?")
                params.append(t)
        if place:
            pids = store.place_ids_for(conn, place)
            if not pids:
                return {"recordings": 0, "since": since, "before": before, "place": place}
            where.append("recordings.place_id IN (%s)" % ",".join("?" * len(pids)))
            params.extend(pids)
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            f"SELECT id, duration, kind, recorded_at, added_at FROM recordings{wsql}", params
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        if not ids:
            return {"recordings": 0, "since": since, "before": before, "place": place}
        marks = ",".join("?" * len(ids))
        people = conn.execute(
            f"SELECT p.name AS name, COUNT(*) AS c FROM recording_people rp JOIN people p ON p.id = rp.person_id"
            f" WHERE rp.recording_id IN ({marks}) GROUP BY p.name ORDER BY c DESC", ids).fetchall()
        places = conn.execute(
            f"SELECT pl.name AS name, COUNT(*) AS c FROM recordings JOIN places pl ON pl.id = recordings.place_id"
            f" WHERE recordings.id IN ({marks}) GROUP BY pl.name ORDER BY c DESC", ids).fetchall()
        tags = conn.execute(
            f"SELECT kind, value, COUNT(*) AS c, AVG(confidence) AS conf FROM recording_tags"
            f" WHERE recording_id IN ({marks}) GROUP BY kind, value ORDER BY c DESC", ids).fetchall()
        kinds = conn.execute(
            f"SELECT kind, COUNT(*) AS c FROM recordings WHERE id IN ({marks}) GROUP BY kind ORDER BY c DESC",
            ids).fetchall()
        times = sorted(r["recorded_at"] or r["added_at"] for r in rows if (r["recorded_at"] or r["added_at"]))
        total = sum(float(r["duration"] or 0) for r in rows)
        return {
            "recordings": len(ids),
            "total_seconds": round(total, 1),
            "total_duration": store.fmt_duration(total),
            "from": store.fmt_time(times[0]) if times else "",
            "to": store.fmt_time(times[-1]) if times else "",
            "people": [{"name": r["name"], "count": r["c"]} for r in people],
            "places": [{"name": r["name"], "count": r["c"]} for r in places],
            "kinds": [{"kind": r["kind"] or "unset", "count": r["c"]} for r in kinds],
            "sounds": [
                {"value": r["value"], "count": r["c"],
                 "avg_confidence": round(r["conf"], 2) if r["conf"] is not None else None}
                for r in tags if r["kind"] == "sound"
            ][:15],
            "tags": [{"value": r["value"], "count": r["c"]} for r in tags if r["kind"] == "tag"][:15],
            "sample_recording_ids": [int(i) for i in ids[-4:]],
        }
    finally:
        conn.close()


def timeline(services, since: str = "", before: str = "", limit: int = 14) -> dict:
    """Recordings grouped by day: date, count, seconds, up to three captions, places, people."""
    conn = runtime.db(services)
    try:
        where: list[str] = []
        params: list[object] = []
        if since:
            t = store.parse_time(since)
            if t is not None:
                where.append("COALESCE(recorded_at, added_at) >= ?")
                params.append(t)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(recorded_at, added_at) <= ?")
                params.append(t)
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            f"SELECT id, recorded_at, added_at, caption, place_id, duration FROM recordings{wsql}"
            f" ORDER BY COALESCE(recorded_at, added_at) DESC, id DESC", params).fetchall()
        days: dict[str, dict] = {}
        for r in rows:
            ts = r["recorded_at"] or r["added_at"]
            stamp = store.fmt_time(ts)  # 'YYYY-MM-DD HH:MM'
            day = stamp[:10]
            d = days.setdefault(day, {"date": day, "count": 0, "seconds": 0.0, "recordings": [], "places": set()})
            d["count"] += 1
            d["seconds"] += float(r["duration"] or 0)
            if len(d["recordings"]) < 3:
                d["recordings"].append({"id": int(r["id"]), "time": stamp[11:16],
                                        "caption": (r["caption"] or "")[:120]})
            if r["place_id"] is not None:
                pn = _place_name(conn, r["place_id"])
                if pn:
                    d["places"].add(pn)
        out = []
        for day in sorted(days, reverse=True)[: max(1, min(60, int(limit or 14)))]:
            d = days[day]
            people = [
                r["name"] for r in conn.execute(
                    "SELECT DISTINCT p.name AS name FROM recording_people rp JOIN people p ON p.id = rp.person_id"
                    " JOIN recordings ON recordings.id = rp.recording_id"
                    " WHERE date(COALESCE(recordings.recorded_at, recordings.added_at), 'unixepoch', 'localtime') = ?",
                    (day,),
                )
            ]
            out.append({"date": day, "count": d["count"], "total_duration": store.fmt_duration(d["seconds"]),
                        "recordings": d["recordings"], "places": sorted(d["places"]), "people": sorted(people)})
        return {"total": len(rows), "days": out}
    finally:
        conn.close()
