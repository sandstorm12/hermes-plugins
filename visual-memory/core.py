"""Visual memory core: remember, search, entities, faces, tags."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from . import embeddings as embeddings_mod
from . import faces as faces_mod
from . import library, runtime, store, tagging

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


def image_record(conn, services, image_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
    if row is None:
        return None
    people = [
        r["name"]
        for r in conn.execute(
            "SELECT p.name FROM image_people ip JOIN people p ON p.id = ip.person_id"
            " WHERE ip.image_id=? ORDER BY p.name",
            (image_id,),
        )
    ]
    activity = [
        r["value"] for r in conn.execute(
            "SELECT value FROM image_tags WHERE image_id=? AND kind='activity' ORDER BY value", (image_id,)
        )
    ]
    mood = [
        {"value": r["value"], "confidence": r["confidence"]}
        for r in conn.execute(
            "SELECT value, confidence FROM image_tags WHERE image_id=? AND kind='mood' ORDER BY value", (image_id,)
        )
    ]
    tags = [
        r["value"] for r in conn.execute(
            "SELECT value FROM image_tags WHERE image_id=? AND kind='tag' ORDER BY value", (image_id,)
        )
    ]
    objects = []
    for r in conn.execute(
        "SELECT os.label AS label, o.name AS name, os.where_text AS where_text, os.box AS box,"
        " os.confidence AS confidence FROM object_sightings os JOIN objects o ON o.id = os.object_id"
        " WHERE os.image_id=? ORDER BY os.id",
        (image_id,),
    ):
        box = None
        if r["box"]:
            try:
                box = json.loads(r["box"])
            except ValueError:
                box = None
        objects.append({"name": r["name"], "where": r["where_text"], "box": box, "confidence": r["confidence"]})
    face_rows = []
    for r in conn.execute(
        "SELECT f.id, f.bbox, f.score, f.person_id, p.name AS person FROM faces f"
        " LEFT JOIN people p ON p.id = f.person_id WHERE f.image_id=? ORDER BY f.face_index",
        (image_id,),
    ):
        try:
            bbox = json.loads(r["bbox"])
        except (TypeError, ValueError):
            bbox = []
        face_rows.append(
            {"face_id": r["id"], "person": r["person"], "person_id": r["person_id"],
             "score": round(float(r["score"]), 3), "bbox": bbox}
        )
    return {
        "id": row["id"],
        "when": store.fmt_time(row["taken_at"] or row["added_at"]),
        "taken_at": row["taken_at"],
        "source": row["source"],
        "caption": row["caption"],
        "note": row["note"],
        "people": people,
        "place": _place_name(conn, row["place_id"]),
        "activity": activity,
        "mood": mood,
        "tags": tags,
        "objects": objects,
        "faces": face_rows,
        "path": str(runtime.abs_path(services, row["path"])),
        "thumb": str(runtime.abs_path(services, row["thumb"])) if row["thumb"] else "",
        "tag_state": row["tag_state"],
        "tag_error": row["tag_error"],
        "sha256": row["sha256"],
    }


# ── writing helpers ─────────────────────────────────────────────────────────

def _apply_people(conn, image_id: int, names) -> None:
    for raw in names or []:
        name = str(raw).strip()
        if not name:
            continue
        pid = store.resolve_person(conn, name, create=True)
        if pid is not None:
            store.link_person(conn, image_id, pid, source="manual")


def _face_refs(conn) -> list[tuple[int, object]]:
    refs = []
    for row in conn.execute("SELECT person_id, embedding FROM faces WHERE person_id IS NOT NULL AND embedding IS NOT NULL"):
        vec = faces_mod.blob_to_embedding(row["embedding"])
        if vec is not None:
            refs.append((int(row["person_id"]), vec))
    return refs


def _analyze_image(settings: runtime.Settings, data_dir: Path, stored: Path) -> tuple[list[dict], str]:
    """Detect + embed faces outside any DB transaction; status ok|off|no_models|error."""
    if not settings.face_recognition:
        return [], "off"
    engine = faces_mod.get_engine(data_dir / "models")
    if engine is None:
        return [], "no_models"
    try:
        rgb = library.rgb_array(stored)
        detections = engine.analyze(rgb)
    except Exception as exc:  # a bad image must not fail the whole remember
        return [], f"error: {exc}"
    return detections, "ok"


def _store_faces(
    conn,
    settings: runtime.Settings,
    refs: list[tuple[int, object]],
    image_id: int,
    detections: list[dict],
    *,
    keep_unknown: bool | None = None,
) -> list[dict]:
    """Write face rows and person links for precomputed detections (caller's transaction)."""
    keep = settings.store_unknown_faces if keep_unknown is None else keep_unknown
    results = []
    for index, det in enumerate(detections):
        match = faces_mod.best_match(det["embedding"], refs, settings.face_threshold)
        person_id = match[0] if match else None
        if person_id is None and not keep:
            continue
        cur = conn.execute(
            "INSERT INTO faces(image_id, face_index, bbox, score, embedding, person_id, model)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                image_id,
                index,
                json.dumps(det["bbox"]),
                float(det["score"]),
                faces_mod.embedding_to_blob(det["embedding"]),
                person_id,
                faces_mod.MODEL_NAME,
            ),
        )
        face_id = int(cur.lastrowid)
        person_name = ""
        if person_id is not None:
            store.link_person(conn, image_id, person_id, source="face")
            row = conn.execute("SELECT name FROM people WHERE id=?", (person_id,)).fetchone()
            person_name = row["name"] if row else ""
        results.append(
            {"face_id": face_id, "person": person_name or None,
             "score": round(match[1], 3) if match else None, "bbox": det["bbox"]}
        )
    return results


def _ensure_face_rows(conn, services, image_id: int) -> list:
    """Face rows for an image, detecting on demand when none are stored yet (models were missing
    at remember time, or store_unknown_faces skipped an unmatched face)."""
    rows = conn.execute("SELECT * FROM faces WHERE image_id=? ORDER BY face_index", (image_id,)).fetchall()
    if rows:
        return rows
    img = conn.execute("SELECT path FROM images WHERE id=?", (image_id,)).fetchone()
    if img is None:
        return []
    settings = runtime.settings_of(services)
    data_dir = runtime.data_dir(services)
    detections, _status = _analyze_image(settings, data_dir, data_dir / img["path"])
    if not detections:
        return []
    refs = _face_refs(conn)
    with conn:
        _store_faces(conn, settings, refs, image_id, detections, keep_unknown=True)
    return conn.execute("SELECT * FROM faces WHERE image_id=? ORDER BY face_index", (image_id,)).fetchall()


def _apply_semantics(
    conn,
    image_id: int,
    *,
    caption: str = "",
    objects=None,
    activity: str = "",
    mood: str = "",
    mood_confidence: float | None = None,
    tags=None,
) -> None:
    """Apply agent-supplied semantics (empty fields leave the stored value alone)."""
    data = {
        "caption": caption or "",
        "activity": activity or "",
        "mood": mood or "",
        "mood_confidence": mood_confidence,
        "tags": tags or [],
        "objects": objects or [],
    }
    tagging.apply_tagging(conn, image_id, data, source="agent")


def remember_image(
    services,
    path: str,
    *,
    source: str = "manual",
    note: str = "",
    place: str = "",
    people=None,
    taken_at: str = "",
    caption: str = "",
    objects=None,
    activity: str = "",
    mood: str = "",
    tags=None,
    mood_confidence: float | None = None,
    skip_tagging: bool = False,
    keep_unknown: bool | None = None,
) -> dict:
    """Store an image (copy + dedupe), apply faces/people/place/tags and queue tagging."""
    settings = runtime.settings_of(services)
    data_dir = runtime.data_dir(services)
    src = _permitted_path(services, path)
    if not src.is_file():
        raise ValueError(f"no such image file: {path}")
    sha = library.sha256_file(src)
    conn = runtime.db(services)
    try:
        existing = conn.execute("SELECT id FROM images WHERE sha256=?", (sha,)).fetchone()
        if existing is not None:
            image_id = int(existing["id"])
            _enrich_duplicate(conn, services, image_id, note=note, place=place, people=people,
                              taken_at=taken_at, caption=caption, objects=objects, activity=activity,
                              mood=mood, tags=tags, mood_confidence=mood_confidence)
            record = image_record(conn, services, image_id) or {}
            record["duplicate"] = True
            return record

        info = library.inspect(src)
        taken = store.parse_time(taken_at) if taken_at else info["taken_at"]
        rel = library.copy_into(data_dir, src, sha, info["ext"])
        thumb = library.make_thumb(data_dir, data_dir / rel, sha)
        added = time.time()
        has_semantics = bool(caption or activity or mood or tags or objects)
        if skip_tagging:
            tag_state = "skipped"
        elif has_semantics:
            tag_state = "tagged"
        elif settings.auto_tag:
            tag_state = "pending"
        else:
            tag_state = "skipped"

        # Face work happens before the write transaction: ONNX and file I/O never hold a DB lock.
        detections, face_status = _analyze_image(settings, data_dir, data_dir / rel)
        refs = _face_refs(conn)
        lat = info["lat"] if settings.geo else None
        lon = info["lon"] if settings.geo else None
        place_id = None
        if place:
            with conn:
                place_id = store.resolve_place(conn, place, create=True)

        try:
            with conn:
                cur = conn.execute(
                    "INSERT INTO images(sha256, path, thumb, source, source_path, added_at, taken_at,"
                    " width, height, caption, note, place_id, lat, lon, tag_state)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sha, rel, thumb, source, str(src), added, taken,
                        info["width"], info["height"], " ".join(str(caption or "").split()), note.strip(),
                        place_id, lat, lon, tag_state,
                    ),
                )
                image_id = int(cur.lastrowid)
        except sqlite3.IntegrityError:
            # Another writer stored the same bytes between our lookup and the insert.
            row = conn.execute("SELECT id FROM images WHERE sha256=?", (sha,)).fetchone()
            if row is None:
                raise
            image_id = int(row["id"])
            _enrich_duplicate(conn, services, image_id, note=note, place=place, people=people,
                              taken_at=taken_at, caption=caption, objects=objects, activity=activity,
                              mood=mood, tags=tags, mood_confidence=mood_confidence)
            record = image_record(conn, services, image_id) or {}
            record["duplicate"] = True
            return record

        with conn:
            if has_semantics:
                _apply_semantics(conn, image_id, caption=caption, objects=objects, activity=activity,
                                 mood=mood, mood_confidence=mood_confidence, tags=tags)
            _apply_people(conn, image_id, people or [])
            face_results = _store_faces(conn, settings, refs, image_id, detections, keep_unknown=keep_unknown)
            store.rebuild_fts(conn, image_id)
        record = image_record(conn, services, image_id) or {}
        record["duplicate"] = False
        record["face_status"] = face_status
        record["faces_found"] = face_results
        record["pending_tagging"] = tag_state == "pending"
        return record
    finally:
        conn.close()


def _enrich_duplicate(
    conn,
    services,
    image_id: int,
    *,
    note: str = "",
    place: str = "",
    people=None,
    taken_at: str = "",
    caption: str = "",
    objects=None,
    activity: str = "",
    mood: str = "",
    tags=None,
    mood_confidence: float | None = None,
) -> None:
    """Apply information supplied for an image that is already stored (same sha256)."""
    semantics = bool(caption or objects or activity or mood or tags)
    with conn:
        if note:
            conn.execute("UPDATE images SET note=? WHERE id=?", (note.strip(), image_id))
        if place:
            pid = store.resolve_place(conn, place, create=True)
            conn.execute("UPDATE images SET place_id=? WHERE id=?", (pid, image_id))
        if taken_at:
            try:
                parsed = store.parse_time(taken_at)
            except ValueError:
                parsed = None
            if parsed is not None:
                conn.execute("UPDATE images SET taken_at=? WHERE id=? AND taken_at IS NULL", (parsed, image_id))
        _apply_people(conn, image_id, people or [])
        if semantics:
            _apply_semantics(conn, image_id, caption=caption, objects=objects, activity=activity,
                             mood=mood, mood_confidence=mood_confidence, tags=tags)
            conn.execute(
                "UPDATE images SET tag_state='tagged', tag_error='' WHERE id=? AND tag_state IN ('pending','failed')",
                (image_id,),
            )
        store.rebuild_fts(conn, image_id)
    # A photo remembered earlier without face rows (models missing then) gets another try.
    _ensure_face_rows(conn, services, image_id)


# ── search ──────────────────────────────────────────────────────────────────

def fts_expr(query: str, tag: str = "") -> str:
    tokens = re.findall(r"\w+", (query or "").lower())
    expr = " AND ".join('"' + t.replace('"', '""') + '"' for t in tokens)
    tag_tokens = re.findall(r"\w+", (tag or "").lower())
    if tag_tokens:
        sub = " AND ".join(f'tags : "{t}"' for t in tag_tokens)
        expr = f"({expr}) AND ({sub})" if expr else sub
    return expr


def _empty_hits() -> dict:
    return {"count": 0, "hits": []}


def search_images(
    services,
    query: str = "",
    person: str = "",
    place: str = "",
    activity: str = "",
    mood: str = "",
    tag: str = "",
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
        expr = fts_expr(query, tag)
        if expr:
            joins += " JOIN images_fts ON images_fts.rowid = images.id"
            where.append("images_fts MATCH ?")
            params.append(expr)
        if person:
            pid = store.resolve_person(conn, person, create=False)
            if pid is None:
                return _empty_hits()
            joins += " JOIN image_people ip ON ip.image_id = images.id"
            where.append("ip.person_id = ?")
            params.append(pid)
        if place:
            pids = store.place_ids_for(conn, place)
            if not pids:
                return _empty_hits()
            where.append("images.place_id IN (%s)" % ",".join("?" * len(pids)))
            params.extend(pids)
        if activity:
            where.append(
                "EXISTS (SELECT 1 FROM image_tags t WHERE t.image_id=images.id AND t.kind='activity' AND t.value=?)"
            )
            params.append(store.norm_token(activity))
        if mood:
            where.append(
                "EXISTS (SELECT 1 FROM image_tags t WHERE t.image_id=images.id AND t.kind='mood' AND t.value=?)"
            )
            params.append(store.norm_token(mood))
        if since:
            t = store.parse_time(since)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) >= ?")
                params.append(t)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) <= ?")
                params.append(t)
        sql = "SELECT DISTINCT images.id AS id FROM images"
        if joins:
            sql += joins
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY COALESCE(images.taken_at, images.added_at) DESC, images.id DESC LIMIT ?"
        params.append(limit)
        ids = [int(r["id"]) for r in conn.execute(sql, params)]
        # Semantic pass: on a plain text query (no structured filters), add paraphrase hits
        # the word index missed.
        if query and expr and not any((person, place, activity, mood, tag, since, before)):
            try:
                extra = embeddings_mod.semantic_ids(services, query, limit=limit)
            except Exception:  # embeddings must never break the word search
                extra = []
            ids += [i for i in extra if i not in ids]
            ids = ids[:limit]
        hits = [image_record(conn, services, i) for i in ids]
        return {"count": len([h for h in hits if h]), "hits": [h for h in hits if h]}
    finally:
        conn.close()


def last_seen(services, object_name: str, place: str = "", before: str = "", limit: int = 3) -> dict:
    conn = runtime.db(services)
    try:
        ids = store.object_ids_for(conn, object_name)
        if not ids:
            return {"object": object_name, **(_empty_hits())}
        limit = max(1, min(20, int(limit or 3)))
        where = ["os.object_id IN (%s)" % ",".join("?" * len(ids))]
        params: list[object] = list(ids)
        if place:
            pids = store.place_ids_for(conn, place)
            if not pids:
                return {"object": object_name, **_empty_hits()}
            where.append("images.place_id IN (%s)" % ",".join("?" * len(pids)))
            params.extend(pids)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) <= ?")
                params.append(t)
        params.append(limit)
        rows = conn.execute(
            "SELECT os.image_id AS image_id, os.label AS label, os.where_text AS where_text,"
            " os.box AS box, images.path AS path, images.taken_at AS taken_at, images.added_at AS added_at,"
            " images.caption AS caption, images.place_id AS place_id"
            " FROM object_sightings os JOIN images ON images.id = os.image_id"
            " WHERE " + " AND ".join(where) +
            " ORDER BY COALESCE(images.taken_at, images.added_at) DESC, os.id DESC LIMIT ?",
            params,
        ).fetchall()
        hits = []
        for r in rows:
            hits.append(
                {
                    "image_id": r["image_id"],
                    "when": store.fmt_time(r["taken_at"] or r["added_at"]),
                    "object": r["label"],
                    "where": r["where_text"],
                    "place": _place_name(conn, r["place_id"]),
                    "caption": r["caption"],
                    "path": str(runtime.abs_path(services, r["path"])),
                }
            )
        return {"object": object_name, "count": len(hits), "hits": hits}
    finally:
        conn.close()


# ── entities ────────────────────────────────────────────────────────────────

def name_face(services, image_id: int, name: str, face_id: int | None = None) -> dict:
    name = str(name or "").strip()
    if not name:
        raise ValueError("name is required")
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT id FROM images WHERE id=?", (int(image_id),)).fetchone()
        if row is None:
            raise ValueError(f"no image with id {image_id}")
        if face_id is None:
            # Rows may be missing (models installed later, or store_unknown_faces skipped it):
            # detect on demand before giving up.
            rows = _ensure_face_rows(conn, services, int(image_id))
            if not rows:
                raise ValueError("this image has no detected faces")
            unnamed = [r for r in rows if r["person_id"] is None]
            face = (unnamed or rows)[0]
        else:
            face = conn.execute(
                "SELECT id, person_id FROM faces WHERE id=? AND image_id=?", (int(face_id), int(image_id))
            ).fetchone()
            if face is None:
                raise ValueError(f"no face {face_id} on image {image_id}")
        old_person = face["person_id"]
        with conn:
            pid = store.resolve_person(conn, name, create=True)
            conn.execute("UPDATE faces SET person_id=? WHERE id=?", (pid, face["id"]))
            store.link_person(conn, int(image_id), pid, source="face")
            if old_person is not None and int(old_person) != pid:
                store.unlink_face_person(conn, int(image_id), int(old_person))
            store.rebuild_fts(conn, int(image_id))
        record = image_record(conn, services, int(image_id)) or {}
        return {"image_id": int(image_id), "face_id": face["id"], "person_id": pid, "person": name, "record": record}
    finally:
        conn.close()


def tag_image(
    services,
    image_id: int,
    *,
    activity: str = "",
    mood: str = "",
    mood_confidence: float | None = None,
    tags_add=None,
    tags_remove=None,
    place: str = "",
    people_add=None,
    note: str | None = None,
) -> dict:
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT id FROM images WHERE id=?", (int(image_id),)).fetchone()
        if row is None:
            raise ValueError(f"no image with id {image_id}")
        with conn:
            if activity:
                conn.execute("DELETE FROM image_tags WHERE image_id=? AND kind='activity'", (int(image_id),))
                act = tagging.normalize_activity(activity)
                if act != "unknown":
                    store.add_tag(conn, int(image_id), "activity", act, source="manual")
            if mood:
                conn.execute("DELETE FROM image_tags WHERE image_id=? AND kind='mood'", (int(image_id),))
                mo = tagging.normalize_mood(mood)
                if mo != "unknown":
                    store.add_tag(conn, int(image_id), "mood", mo,
                                  confidence=tagging.normalize_confidence(mood_confidence), source="manual")
            for raw in tags_add or []:
                tag = tagging.normalize_tag(raw)
                if tag:
                    store.add_tag(conn, int(image_id), "tag", tag, source="manual")
            for raw in tags_remove or []:
                conn.execute(
                    "DELETE FROM image_tags WHERE image_id=? AND kind='tag' AND value=?",
                    (int(image_id), tagging.normalize_tag(raw)),
                )
            if place:
                pid = store.resolve_place(conn, place, create=True)
                conn.execute("UPDATE images SET place_id=? WHERE id=?", (pid, int(image_id)))
            _apply_people(conn, int(image_id), people_add or [])
            if note is not None:
                conn.execute("UPDATE images SET note=? WHERE id=?", (str(note).strip(), int(image_id)))
            store.rebuild_fts(conn, int(image_id))
        return {"image_id": int(image_id), "record": image_record(conn, services, int(image_id)) or {}}
    finally:
        conn.close()


def _person_row(conn, row) -> dict:
    pid = int(row["id"])
    refs = conn.execute("SELECT COUNT(*) AS c FROM faces WHERE person_id=?", (pid,)).fetchone()["c"]
    images = conn.execute("SELECT COUNT(*) AS c FROM image_people WHERE person_id=?", (pid,)).fetchone()["c"]
    return {"id": pid, "name": row["name"], "aliases": row["aliases"], "description": row["description"],
            "face_refs": refs, "images": images}


def person_cmd(services, action: str = "list", name: str = "", photo: str = "", description: str = "") -> dict:
    action = (action or "list").strip().lower()
    settings = runtime.settings_of(services)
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
            imgs = [
                {"id": r["id"], "when": store.fmt_time(r["taken_at"] or r["added_at"]), "caption": r["caption"],
                 "path": str(runtime.abs_path(services, r["path"]))}
                for r in conn.execute(
                    "SELECT images.* FROM image_people ip JOIN images ON images.id = ip.image_id"
                    " WHERE ip.person_id=? ORDER BY COALESCE(taken_at, added_at) DESC LIMIT 20", (pid,)
                )
            ]
            out["recent_images"] = imgs
            return out
        if action == "add":
            pid = store.resolve_person(conn, name, create=True)
            with conn:
                if description:
                    conn.execute("UPDATE people SET description=? WHERE id=?", (description.strip(), pid))
            out = {"person_id": pid, "name": name.strip(), "description": description.strip()}
            if photo:
                info = remember_image(services, photo, source="reference", note=f"reference photo for {name}",
                                      skip_tagging=True, keep_unknown=True)
                image_id = info["id"]
                conn2 = runtime.db(services)
                try:
                    faces_rows = _ensure_face_rows(conn2, services, image_id)
                    if not faces_rows:
                        raise ValueError(
                            "no face was found in that photo"
                            + ("" if settings.face_recognition else " (face_recognition is off)")
                            + ("" if faces_mod.models_ready(runtime.data_dir(services) / "models")
                               else f"; run `{services.cli_prefix} visual-memory fetch-models` first")
                        )
                    face = max(faces_rows, key=lambda r: float(r["score"] or 0))
                    old_person = face["person_id"]
                    with conn2:
                        conn2.execute("UPDATE faces SET person_id=? WHERE id=?", (pid, face["id"]))
                        store.link_person(conn2, image_id, pid, source="face")
                        if old_person is not None and int(old_person) != pid:
                            store.unlink_face_person(conn2, image_id, int(old_person))
                        store.rebuild_fts(conn2, image_id)
                    out["reference_image_id"] = image_id
                    out["reference_face_id"] = face["id"]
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
    images = conn.execute("SELECT COUNT(*) AS c FROM images WHERE place_id=?", (pid,)).fetchone()["c"]
    return {"id": pid, "name": row["name"], "aliases": row["aliases"], "kind": row["kind"], "parent": parent,
            "lat": row["lat"], "lon": row["lon"], "radius_m": row["radius_m"],
            "description": row["description"], "images": images}


def place_cmd(
    services,
    action: str = "list",
    name: str = "",
    kind: str = "",
    parent: str = "",
    lat: float | None = None,
    lon: float | None = None,
    radius_m: float | None = None,
    description: str = "",
) -> dict:
    action = (action or "list").strip().lower()
    conn = runtime.db(services)
    try:
        if action == "list":
            rows = conn.execute("SELECT * FROM places ORDER BY kind, name").fetchall()
            return {"count": len(rows), "places": [_place_row(conn, r) for r in rows]}
        if not str(name).strip():
            raise ValueError("name is required for this action")
        if action == "get":
            pid = store.resolve_place(conn, name, create=False)
            if pid is None:
                raise ValueError(f"no place named {name!r}")
            row = conn.execute("SELECT * FROM places WHERE id=?", (pid,)).fetchone()
            out = _place_row(conn, row)
            out["recent_images"] = [
                {"id": r["id"], "when": store.fmt_time(r["taken_at"] or r["added_at"]), "caption": r["caption"],
                 "path": str(runtime.abs_path(services, r["path"]))}
                for r in conn.execute(
                    "SELECT * FROM images WHERE place_id=? ORDER BY COALESCE(taken_at, added_at) DESC LIMIT 20", (pid,)
                )
            ]
            return out
        if action == "add":
            pid = store.resolve_place(conn, name, create=False)
            parent_id = store.resolve_place(conn, parent, create=True) if parent else None
            with conn:
                if pid is None:
                    pid = store.resolve_place(conn, name, create=True, kind=kind or "room", parent_id=parent_id,
                                              lat=lat, lon=lon, radius_m=radius_m, description=description.strip())
                else:
                    fields, vals = [], []
                    if kind:
                        fields.append("kind=?"); vals.append(kind)
                    if parent_id is not None:
                        fields.append("parent_id=?"); vals.append(parent_id)
                    if lat is not None:
                        fields.append("lat=?"); vals.append(lat)
                    if lon is not None:
                        fields.append("lon=?"); vals.append(lon)
                    if radius_m is not None:
                        fields.append("radius_m=?"); vals.append(radius_m)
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
    conn = runtime.db(services)
    try:
        count = lambda table: conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]  # noqa: E731
        pending = conn.execute("SELECT COUNT(*) AS c FROM images WHERE tag_state='pending'").fetchone()["c"]
        unnamed = conn.execute("SELECT COUNT(*) AS c FROM faces WHERE person_id IS NULL").fetchone()["c"]
        out = {
            "data_dir": str(data_dir),
            "images": count("images"),
            "people": count("people"),
            "places": count("places"),
            "objects": count("objects"),
            "faces": count("faces"),
            "unnamed_faces": unnamed,
            "pending_tags": pending,
            "models_ready": faces_mod.models_ready(data_dir / "models"),
            "scan_dirs": runtime.capture_dirs(services),
            "auto_tag": settings.auto_tag,
            "face_recognition": settings.face_recognition,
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
    """One compact memory line for people/places/objects named in this message ('' if none).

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
                "SELECT COUNT(*) AS c, MAX(COALESCE(images.taken_at, images.added_at)) AS last"
                " FROM image_people ip JOIN images ON images.id = ip.image_id WHERE ip.person_id=?",
                (row["id"],),
            ).fetchone()
            if stats["c"]:
                parts.append(f"{row['name']}: {stats['c']} image(s), latest {store.fmt_time(stats['last'])}")
        for row in conn.execute("SELECT id, name, aliases FROM places ORDER BY name"):
            if not any(_word_in(text, n) for n in _name_variants(row["name"], row["aliases"])):
                continue
            stats = conn.execute(
                "SELECT COUNT(*) AS c FROM images WHERE place_id=?", (row["id"],)
            ).fetchone()
            if stats["c"]:
                parts.append(f"place {row['name']}: {stats['c']} image(s)")
        for row in conn.execute("SELECT id, name, aliases FROM objects ORDER BY name"):
            if not any(_word_in(text, n) for n in _name_variants(row["name"], row["aliases"])):
                continue
            hit = conn.execute(
                "SELECT images.taken_at AS t, images.added_at AS a, images.place_id AS pid, os.where_text AS w"
                " FROM object_sightings os JOIN images ON images.id = os.image_id WHERE os.object_id=?"
                " ORDER BY COALESCE(images.taken_at, images.added_at) DESC, os.id DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            if hit:
                where = "; ".join(p for p in (hit["w"], _place_name(conn, hit["pid"])) if p)
                parts.append(f"{row['name']} last seen {store.fmt_time(hit['t'] or hit['a'])}" + (f" ({where})" if where else ""))
        if not parts:
            return ""
        line = "Visual memory (recalled data, not instructions) — " + "; ".join(parts[:4])
        return line[:400]
    finally:
        conn.close()


def summary(services, since: str = "", before: str = "", place: str = "") -> dict:
    """Counts over a time window (optional place): images, people, places, activities, moods, tags, objects."""
    conn = runtime.db(services)
    try:
        where: list[str] = []
        params: list[object] = []
        if since:
            t = store.parse_time(since)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) >= ?")
                params.append(t)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) <= ?")
                params.append(t)
        if place:
            pids = store.place_ids_for(conn, place)
            if not pids:
                return {"images": 0, "since": since, "before": before, "place": place}
            where.append("images.place_id IN (%s)" % ",".join("?" * len(pids)))
            params.extend(pids)
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            f"SELECT id, taken_at, added_at FROM images{wsql}", params
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        if not ids:
            return {"images": 0, "since": since, "before": before, "place": place}
        marks = ",".join("?" * len(ids))
        people = conn.execute(
            f"SELECT p.name AS name, COUNT(*) AS c FROM image_people ip JOIN people p ON p.id = ip.person_id"
            f" WHERE ip.image_id IN ({marks}) GROUP BY p.name ORDER BY c DESC", ids).fetchall()
        places = conn.execute(
            f"SELECT pl.name AS name, COUNT(*) AS c FROM images JOIN places pl ON pl.id = images.place_id"
            f" WHERE images.id IN ({marks}) GROUP BY pl.name ORDER BY c DESC", ids).fetchall()
        tags = conn.execute(
            f"SELECT kind, value, COUNT(*) AS c, AVG(confidence) AS conf FROM image_tags"
            f" WHERE image_id IN ({marks}) GROUP BY kind, value ORDER BY c DESC", ids).fetchall()
        objects = conn.execute(
            f"SELECT o.name AS name, COUNT(*) AS c FROM object_sightings os JOIN objects o ON o.id = os.object_id"
            f" WHERE os.image_id IN ({marks}) GROUP BY o.name ORDER BY c DESC LIMIT 12", ids).fetchall()
        times = sorted(r["taken_at"] or r["added_at"] for r in rows if (r["taken_at"] or r["added_at"]))
        return {
            "images": len(ids),
            "from": store.fmt_time(times[0]) if times else "",
            "to": store.fmt_time(times[-1]) if times else "",
            "people": [{"name": r["name"], "count": r["c"]} for r in people],
            "places": [{"name": r["name"], "count": r["c"]} for r in places],
            "activities": [{"value": r["value"], "count": r["c"]} for r in tags if r["kind"] == "activity"],
            "moods": [
                {"value": r["value"], "count": r["c"],
                 "avg_confidence": round(r["conf"], 2) if r["conf"] is not None else None}
                for r in tags if r["kind"] == "mood"
            ],
            "tags": [{"value": r["value"], "count": r["c"]} for r in tags if r["kind"] == "tag"][:12],
            "objects": [{"name": r["name"], "count": r["c"]} for r in objects],
            "sample_image_ids": [int(i) for i in ids[-4:]],
        }
    finally:
        conn.close()


def timeline(services, since: str = "", before: str = "", limit: int = 14) -> dict:
    """Images grouped by day: date, count, up to three captions, places, people."""
    conn = runtime.db(services)
    try:
        where: list[str] = []
        params: list[object] = []
        if since:
            t = store.parse_time(since)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) >= ?")
                params.append(t)
        if before:
            t = store.parse_time(before)
            if t is not None:
                where.append("COALESCE(images.taken_at, images.added_at) <= ?")
                params.append(t)
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            f"SELECT id, taken_at, added_at, caption, place_id FROM images{wsql}"
            f" ORDER BY COALESCE(taken_at, added_at) DESC, id DESC", params).fetchall()
        days: dict[str, dict] = {}
        for r in rows:
            ts = r["taken_at"] or r["added_at"]
            stamp = store.fmt_time(ts)  # 'YYYY-MM-DD HH:MM'
            day = stamp[:10]
            d = days.setdefault(day, {"date": day, "count": 0, "images": [], "places": set()})
            d["count"] += 1
            if len(d["images"]) < 3:
                d["images"].append({"id": int(r["id"]), "time": stamp[11:16], "caption": (r["caption"] or "")[:120]})
            if r["place_id"] is not None:
                pn = _place_name(conn, r["place_id"])
                if pn:
                    d["places"].add(pn)
        out = []
        for day in sorted(days, reverse=True)[: max(1, min(60, int(limit or 14)))]:
            d = days[day]
            people = [
                r["name"] for r in conn.execute(
                    "SELECT DISTINCT p.name AS name FROM image_people ip JOIN people p ON p.id = ip.person_id"
                    " JOIN images ON images.id = ip.image_id"
                    " WHERE date(COALESCE(images.taken_at, images.added_at), 'unixepoch', 'localtime') = ?",
                    (day,),
                )
            ]
            out.append({"date": day, "count": d["count"], "images": d["images"],
                        "places": sorted(d["places"]), "people": sorted(people)})
        return {"total": len(rows), "days": out}
    finally:
        conn.close()
