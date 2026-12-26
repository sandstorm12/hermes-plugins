"""Tagging with the main model: caption, objects, activity, mood, tags.

One call per image through `services.llm.structured` with `task=None`, which routes
to the active profile's main model. No local VLM, no GPU, no model key.
"""
from __future__ import annotations

import json
import logging
import time

from . import runtime
from . import library
from . import store

logger = logging.getLogger(__name__)

ACTIVITIES = (
    "sitting",
    "standing",
    "walking",
    "cooking",
    "eating",
    "sleeping",
    "at the laptop",
    "on the phone",
    "in the bathroom",
    "other",
    "unknown",
)
MOODS = ("calm", "happy", "tired", "focused", "stressed", "neutral", "unknown")

TAG_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "objects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "where": {"type": "string"},
                },
                "required": ["name", "where"],
            },
        },
        "activity": {"type": "string", "enum": list(ACTIVITIES)},
        "mood": {"type": "string", "enum": list(MOODS)},
        "mood_confidence": {"type": "number"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["caption", "objects", "activity", "mood", "mood_confidence", "tags"],
}

INSTRUCTIONS = (
    "You are tagging one photo for a personal visual-memory library. Return one JSON object:\n"
    "- caption: 1-2 plain sentences saying what the photo shows (people, objects, setting).\n"
    "- objects: up to 12 salient objects, each {\"name\": lowercase singular noun, "
    "\"where\": short phrase for its place in the frame, e.g. 'right edge of the desk'}.\n"
    "- activity: exactly one of: " + ", ".join(ACTIVITIES) + ".\n"
    "- mood: apparent expression/posture cues only (never a claim about anyone's inner state), "
    "exactly one of: " + ", ".join(MOODS) + "; use unknown when unsure.\n"
    "- mood_confidence: 0.0 to 1.0.\n"
    "- tags: up to 8 short lowercase labels: setting (desk, kitchen), lighting (dim, daylight), "
    "time of day (morning, evening), event (meal, guests).\n"
    "Do not guess a person's name; say 'a person' when you do not know."
)


def normalize_activity(value: object) -> str:
    text = " ".join(str(value or "").strip().lower().split())
    return text if text in ACTIVITIES else "other"


def normalize_mood(value: object) -> str:
    text = " ".join(str(value or "").strip().lower().split())
    return text if text in MOODS else "unknown"


def normalize_tag(value: object) -> str:
    return " ".join(str(value or "").strip().lower().split())[:60]


def normalize_confidence(value: object) -> float | None:
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return max(0.0, min(1.0, f))


async def _structured(services, instructions: str, inputs):
    """Call the main model through the SDK LLM service.

    The background worker runs outside a turn, and a multiplexed gateway only
    installs the profile's secret scope for a turn; a copy of that profile's
    last turn contextvars (captured in the `turn.before_start` hook) travels
    with the call. `task=None` selects the profile's main model.
    """
    import asyncio

    home = runtime.home_key(services)

    def call():
        return runtime.run_in_turn_context(
            home, services.llm.structured, instructions, inputs,
            schema=TAG_SCHEMA, task=None, purpose="visual_memory_tag", temperature=0.2, timeout=120,
        )

    completion = await asyncio.to_thread(call)
    if completion is None:  # no turn has run for this profile yet
        raise RuntimeError("no turn context for this profile yet")
    return completion


def apply_tagging(conn, image_id: int, data: dict, *, source: str = "model") -> None:
    """Write one tagging result over the image row (caption only if still empty unless source=model)."""
    caption = " ".join(str(data.get("caption") or "").split())[:1200]
    if caption:
        conn.execute("UPDATE images SET caption=? WHERE id=? AND caption=''", (caption, image_id))
    for obj in data.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        name = obj.get("name")
        if not name:
            continue
        store.remember_object(conn, image_id, str(name), str(obj.get("where") or ""), obj.get("box"), None)
    activity_raw = str(data.get("activity") or "").strip()
    if activity_raw:
        activity = normalize_activity(activity_raw)
        if activity != "unknown":
            conn.execute("DELETE FROM image_tags WHERE image_id=? AND kind='activity'", (image_id,))
            store.add_tag(conn, image_id, "activity", activity, source=source)
    mood_raw = str(data.get("mood") or "").strip()
    if mood_raw:
        mood = normalize_mood(mood_raw)
        confidence = normalize_confidence(data.get("mood_confidence"))
        conn.execute("DELETE FROM image_tags WHERE image_id=? AND kind='mood'", (image_id,))
        if mood != "unknown":
            store.add_tag(conn, image_id, "mood", mood, confidence=confidence, source=source)
    for raw in data.get("tags") or []:
        tag = normalize_tag(raw)
        if tag:
            store.add_tag(conn, image_id, "tag", tag, source=source)
    store.rebuild_fts(conn, image_id)


def _claim_pending(conn, stale_after: float = 600.0) -> dict | None:
    """Claim the oldest pending image for tagging (or a stale claim); returns id/path/times."""
    now = time.time()
    row = conn.execute(
        "UPDATE images SET tag_state='tagging', tag_claimed_at=?"
        " WHERE id = ("
        "   SELECT id FROM images WHERE tag_state='pending'"
        "   OR (tag_state='tagging' AND COALESCE(tag_claimed_at, 0) < ?)"
        "   ORDER BY id LIMIT 1"
        " ) RETURNING id, path, added_at, taken_at",
        (now, now - stale_after),
    ).fetchone()
    conn.commit()
    if row is None:
        return None
    return dict(row)


async def run_one(services) -> bool:
    """Tag one pending image with the main model. True when an image was processed."""
    settings = runtime.settings_of(services)
    if not settings.auto_tag:
        return False
    # No turn has run for this profile yet: the call would fail unscoped and burn attempts.
    if not runtime.has_turn_context(runtime.home_key(services)):
        return False
    conn = runtime.db(services)
    try:
        job = _claim_pending(conn)
        if job is None:
            return False
        image_id = int(job["id"])
        path = runtime.abs_path(services, job["path"])
        try:
            jpeg = library.jpeg_bytes(path, max_px=settings.tag_image_max_px)
            stamp = store.fmt_time(job.get("taken_at") or job.get("added_at"))
            note = f"Photo time: {stamp}. " if stamp else ""
            completion = await _structured(
                services, INSTRUCTIONS, [note + "Tag this photo.", ("image/jpeg", jpeg)]
            )
            data = getattr(completion, "data", None)
            if not isinstance(data, dict):
                raise ValueError("the model returned no JSON object for the image")
            with conn:
                apply_tagging(conn, image_id, data, source="model")
                conn.execute(
                    "UPDATE images SET tag_state='tagged', tag_error='', tag_claimed_at=NULL,"
                    " tag_attempts=0 WHERE id=?",
                    (image_id,),
                )
            return True
        except Exception as exc:  # retry twice more, then stop; the worker backs off
            message = str(exc) or exc.__class__.__name__
            with conn:
                conn.execute(
                    "UPDATE images SET"
                    " tag_state=CASE WHEN tag_attempts + 1 >= 3 THEN 'failed' ELSE 'pending' END,"
                    " tag_attempts=tag_attempts + 1, tag_claimed_at=NULL, tag_error=? WHERE id=?",
                    (message[:500], image_id),
                )
            logger.warning("visual-memory: tagging image %s failed: %s", image_id, message)
            raise
    finally:
        conn.close()


def reset_failed(services) -> int:
    """Put failed images (and stale claims) back to pending so the worker retries them."""
    conn = runtime.db(services)
    try:
        with conn:
            cur = conn.execute(
                "UPDATE images SET tag_state='pending', tag_attempts=0, tag_error='', tag_claimed_at=NULL"
                " WHERE tag_state='failed' OR (tag_state='tagging' AND COALESCE(tag_claimed_at, 0) < ?)",
                (time.time() - 600.0,),
            )
            return cur.rowcount
    finally:
        conn.close()
