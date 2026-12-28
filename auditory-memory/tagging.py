"""Processing pipeline for one recording: transcribe → diarize → tag.

- transcribe: faster-whisper on CPU (state 'pending').
- diarize: sherpa-onnx speaker turns + voice embeddings, matched to people (state 'diarize').
- tag: local AudioSet sound events + one main-model call for caption, kind and tags (state 'tag').

A recording moves pending → diarize → tag → done. A failed stage keeps its state, records the
error, and after 3 attempts becomes 'failed' (reset with `auditory-memory retag`).
"""
from __future__ import annotations

import json
import logging
import time

from . import library, runtime, sounds, store, transcribe, voices

logger = logging.getLogger(__name__)

KINDS = ("voice_note", "conversation", "meeting", "call", "ambient", "music", "other")
STAGES = ("pending", "diarize", "tag")
MAX_ATTEMPTS = 3
CLAIM_STALE_S = 900.0

TAG_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["caption", "kind", "tags"],
}

INSTRUCTIONS = (
    "You are captioning one audio recording for a personal auditory-memory library. You are given "
    "a speech-to-text transcript (may be empty or have recognition errors), local sound-event "
    "labels, the duration and the time — you do not hear the audio itself. Return one JSON object:\n"
    "- caption: 1-2 plain sentences saying what the recording is: who speaks (only names given in "
    "the input, else 'a person'), what is said or what happens. Do not invent details that are "
    "not in the input.\n"
    "- kind: exactly one of: " + ", ".join(KINDS) + ".\n"
    "- tags: up to 8 short lowercase labels: topic, setting, language, tone, recurring thing.\n"
    "Never guess a person's name; never claim to know how anyone feels."
)


def normalize_kind(value: object) -> str:
    text = " ".join(str(value or "").strip().lower().split())
    return text if text in KINDS else ""


def normalize_tag(value: object) -> str:
    return " ".join(str(value or "").strip().lower().split())[:60]


# ── main-model tagging ──────────────────────────────────────────────────────

async def _structured(services, instructions: str, inputs):
    """Call the main model through the SDK LLM service (task=None = active profile's main model).

    The background worker runs outside a turn; a copy of the profile's last turn contextvars
    (captured in the `turn.before_start` hook) carries the secret scope with the call.
    """
    import asyncio

    home = runtime.home_key(services)

    def call():
        return runtime.run_in_turn_context(
            home, services.llm.structured, instructions, inputs,
            schema=TAG_SCHEMA, task=None, purpose="auditory_memory_tag", temperature=0.2, timeout=120,
        )

    completion = await asyncio.to_thread(call)
    if completion is None:  # no turn has run for this profile yet
        raise RuntimeError("no turn context for this profile yet")
    return completion


def apply_tagging(conn, recording_id: int, data: dict, *, source: str = "model") -> None:
    """Write one tagging result onto the recording (caption/kind only when still empty)."""
    caption = " ".join(str(data.get("caption") or "").split())[:1200]
    if caption:
        conn.execute("UPDATE recordings SET caption=? WHERE id=? AND caption=''", (caption, recording_id))
    kind_raw = str(data.get("kind") or "").strip()
    if kind_raw:
        kind = normalize_kind(kind_raw)
        if kind:
            conn.execute("UPDATE recordings SET kind=? WHERE id=? AND kind=''", (kind, recording_id))
    for raw in data.get("tags") or []:
        tag = normalize_tag(raw)
        if tag:
            store.add_tag(conn, recording_id, "tag", tag, source=source)
    store.rebuild_fts(conn, recording_id)


# ── job selection and claims ────────────────────────────────────────────────

def _models_dir(services):
    return runtime.data_dir(services) / "models"


def _job_ready(row, services, settings) -> bool:
    """Is this stage runnable now (its model/setting is available)?"""
    state = row["state"]
    models = _models_dir(services)
    if state == "pending":
        if not settings.transcribe:
            return True
        return transcribe.models_ready(models, settings.whisper_model)
    if state == "diarize":
        if not settings.speaker_recognition:
            return True
        return voices.models_ready(models)
    if state == "tag":
        if settings.auto_tag and not runtime.has_turn_context(runtime.home_key(services)):
            return False  # the model call would fail unscoped; wait for a turn
        return True
    return False


def _next_job(conn, services, settings) -> dict | None:
    rows = conn.execute(
        "SELECT id, state FROM recordings WHERE state IN ('pending','diarize','tag')"
        " AND (claimed_at IS NULL OR claimed_at < ?) ORDER BY id",
        (time.time() - CLAIM_STALE_S,),
    ).fetchall()
    for row in rows:
        if _job_ready(row, services, settings):
            return {"id": int(row["id"]), "state": str(row["state"])}
    return None


def _claim(services, recording_id: int) -> None:
    conn = runtime.db(services)
    try:
        with conn:
            conn.execute("UPDATE recordings SET claimed_at=? WHERE id=?", (time.time(), recording_id))
    finally:
        conn.close()


def _clear_claim(services, recording_id: int) -> None:
    conn = runtime.db(services)
    try:
        with conn:
            conn.execute("UPDATE recordings SET claimed_at=NULL WHERE id=?", (recording_id,))
    finally:
        conn.close()


def _fail(services, recording_id: int, state: str, exc: Exception) -> None:
    message = (str(exc) or exc.__class__.__name__)[:500]
    conn = runtime.db(services)
    try:
        with conn:
            conn.execute(
                "UPDATE recordings SET attempts=attempts+1, error=?, claimed_at=NULL,"
                " stage=?, state=CASE WHEN attempts+1 >= ? THEN 'failed' ELSE state END WHERE id=?",
                (message, state, MAX_ATTEMPTS, recording_id),
            )
    finally:
        conn.close()
    logger.warning("auditory-memory: %s stage of recording %s failed: %s", state, recording_id, message)


# ── stage: transcribe ───────────────────────────────────────────────────────

def _stage_transcribe(services, recording_id: int) -> None:
    settings = runtime.settings_of(services)
    models = _models_dir(services)
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT path, state FROM recordings WHERE id=?", (recording_id,)).fetchone()
        if row is None:
            return
        if not settings.transcribe:
            with conn:
                conn.execute("UPDATE recordings SET state='diarize', attempts=0, error='', stage='' WHERE id=?",
                             (recording_id,))
            return
        samples = library.decode_16k(runtime.abs_path(services, row["path"]))
        result = transcribe.transcribe(models, settings.whisper_model, samples,
                                       language=settings.whisper_language)
        segs = result["segments"]
        duration = round(len(samples) / 16000.0, 3)
        with conn:
            conn.execute("DELETE FROM segments WHERE recording_id=?", (recording_id,))
            for i, seg in enumerate(segs):
                conn.execute(
                    "INSERT INTO segments(recording_id, idx, start, end, text) VALUES (?, ?, ?, ?, ?)",
                    (recording_id, i, float(seg["start"]), float(seg["end"]), str(seg["text"])),
                )
            conn.execute(
                "UPDATE recordings SET has_speech=?, language=?, duration=CASE WHEN duration > 0 THEN duration ELSE ? END,"
                " state='diarize', attempts=0, error='', stage='' WHERE id=?",
                (1 if segs else 0, result["language"] if segs else "", duration, recording_id),
            )
            store.rebuild_fts(conn, recording_id)
    finally:
        conn.close()


# ── stage: diarize ──────────────────────────────────────────────────────────

def _speaker_refs(conn) -> list[tuple[int, object]]:
    """One reference per person: the normalized centroid of all their named speaker embeddings.

    A single clip's print varies with recording conditions (same-voice cosines 0.24-0.47 in the
    field), so each clip alone sits under the 0.5 threshold; the centroid of a person's prints
    was 0.70-0.81 to each of their clips and ~0.1 to other voices.
    """
    import numpy as np

    by_person: dict[int, list] = {}
    for row in conn.execute(
        "SELECT person_id, embedding FROM speakers WHERE person_id IS NOT NULL AND embedding IS NOT NULL"
    ):
        vec = voices.blob_to_embedding(row["embedding"])
        if vec is not None:
            by_person.setdefault(int(row["person_id"]), []).append(vec)
    refs = []
    for person_id, vecs in by_person.items():
        if len(vecs) == 1:
            refs.append((person_id, vecs[0]))
            continue
        centroid = np.mean(np.stack(vecs), axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 1e-12:
            refs.append((person_id, centroid / norm))
    return refs


def _overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def _stage_diarize(services, recording_id: int) -> None:
    settings = runtime.settings_of(services)
    models = _models_dir(services)
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT path, has_speech, state FROM recordings WHERE id=?", (recording_id,)).fetchone()
        if row is None:
            return
        if not settings.speaker_recognition or not voices.models_ready(models) or row["has_speech"] == 0:
            with conn:
                conn.execute("UPDATE recordings SET state='tag', attempts=0, error='', stage='' WHERE id=?",
                             (recording_id,))
            return
        samples = library.decode_16k(runtime.abs_path(services, row["path"]))
        clusters = voices.diarize_and_embed(models, samples, settings.speaker_threshold)
        refs = _speaker_refs(conn)
        seg_rows = conn.execute(
            "SELECT idx, start, end FROM segments WHERE recording_id=? ORDER BY idx", (recording_id,)
        ).fetchall()

        kept = []
        for cluster in clusters:
            match = voices.best_match(cluster["embedding"], refs, settings.match_threshold)
            person_id = match[0] if match else None
            if person_id is None and not settings.store_unknown_speakers and cluster["embedding"] is not None:
                continue
            kept.append({"cluster": cluster, "person_id": person_id,
                         "score": round(match[1], 3) if match else None})

        # Assign each transcript segment to the speaker of the turn it overlaps most.
        assignment: list[int | None] = []
        for seg in seg_rows:
            best_index, best_overlap = None, 0.0
            for index, item in enumerate(kept):
                overlap = sum(_overlap(float(seg["start"]), float(seg["end"]), t["start"], t["end"])
                              for t in item["cluster"]["turns"])
                if overlap > best_overlap:
                    best_index, best_overlap = index, overlap
            assignment.append(best_index)

        with conn:
            conn.execute("DELETE FROM speakers WHERE recording_id=?", (recording_id,))
            conn.execute("DELETE FROM recording_people WHERE recording_id=? AND source='voice'", (recording_id,))
            conn.execute("UPDATE segments SET speaker_index=NULL, person_id=NULL WHERE recording_id=?", (recording_id,))
            for index, item in enumerate(kept):
                cluster = item["cluster"]
                conn.execute(
                    "INSERT INTO speakers(recording_id, speaker_index, embedding, dim, duration, first_start,"
                    " score, person_id, model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        recording_id, index,
                        voices.embedding_to_blob(cluster["embedding"]) if cluster["embedding"] is not None else None,
                        int(cluster["embedding"].shape[0]) if cluster["embedding"] is not None else 0,
                        float(cluster["duration"]), float(cluster["first_start"]), item["score"],
                        item["person_id"], voices.MODEL_NAME,
                    ),
                )
                if item["person_id"] is not None:
                    store.link_person(conn, recording_id, item["person_id"], source="voice")
            for seg, assigned in zip(seg_rows, assignment):
                if assigned is None:
                    continue
                person_id = kept[assigned]["person_id"]
                conn.execute(
                    "UPDATE segments SET speaker_index=?, person_id=? WHERE recording_id=? AND idx=?",
                    (assigned, person_id, recording_id, int(seg["idx"])),
                )
            conn.execute("UPDATE recordings SET state='tag', attempts=0, error='', stage='' WHERE id=?",
                         (recording_id,))
            store.rebuild_fts(conn, recording_id)
    finally:
        conn.close()


# ── stage: tag ──────────────────────────────────────────────────────────────

def _recording_sounds(conn, recording_id: int) -> list[dict]:
    return [
        {"label": r["value"], "prob": float(r["confidence"] or 0.0)}
        for r in conn.execute(
            "SELECT value, confidence FROM recording_tags WHERE recording_id=? AND kind='sound'"
            " ORDER BY COALESCE(confidence, 0) DESC, value", (recording_id,)
        )
    ]


async def _stage_tag(services, recording_id: int) -> None:
    settings = runtime.settings_of(services)
    models = _models_dir(services)
    conn = runtime.db(services)
    try:
        row = conn.execute(
            "SELECT path, caption, kind, duration, recorded_at, added_at, place_id, has_speech"
            " FROM recordings WHERE id=?", (recording_id,)
        ).fetchone()
        if row is None:
            return
        # Local sound events (AudioSet), once.
        if settings.sound_tags and sounds.models_ready(models) and not conn.execute(
            "SELECT 1 FROM recording_tags WHERE recording_id=? AND kind='sound' AND source='local' LIMIT 1",
            (recording_id,),
        ).fetchone():
            samples = library.decode_16k(runtime.abs_path(services, row["path"]))
            events = sounds.tag_samples(models, samples, min_prob=settings.sound_min_prob)
            if events:
                with conn:
                    for event in events:
                        store.add_tag(conn, recording_id, "sound", event["label"],
                                      confidence=event["prob"], source="local")
                    store.rebuild_fts(conn, recording_id)

        transcript = " ".join(
            r["text"] for r in conn.execute(
                "SELECT text FROM segments WHERE recording_id=? ORDER BY idx", (recording_id,)
            )
        ).strip()
        sound_events = _recording_sounds(conn, recording_id)
        people = [
            r["name"] for r in conn.execute(
                "SELECT p.name FROM recording_people rp JOIN people p ON p.id = rp.person_id"
                " WHERE rp.recording_id=? ORDER BY p.name", (recording_id,)
            )
        ]

        if settings.auto_tag and (transcript or sound_events):
            parts = []
            stamp = store.fmt_time(row["recorded_at"] or row["added_at"])
            if stamp:
                parts.append(f"Recording time: {stamp}.")
            parts.append(f"Duration: {store.fmt_duration(row['duration'])}.")
            if people:
                parts.append("People recognised by voice: " + ", ".join(people) + ".")
            if transcript:
                parts.append("Transcript:\n" + transcript[:6000])
            else:
                parts.append("Transcript: (no speech detected)")
            if sound_events:
                parts.append("Local sound events: " + ", ".join(
                    f"{e['label']} ({e['prob']:.2f})" if e["prob"] else e["label"] for e in sound_events
                ) + ".")
            parts.append("Caption this recording.")
            completion = await _structured(services, INSTRUCTIONS, [" ".join(
                p for p in parts if p
            )])
            data = getattr(completion, "data", None)
            if not isinstance(data, dict):
                raise ValueError("the model returned no JSON object for the recording")
            with conn:
                apply_tagging(conn, recording_id, data, source="model")

        with conn:
            conn.execute("UPDATE recordings SET state='done', attempts=0, error='', stage='' WHERE id=?",
                         (recording_id,))
            store.rebuild_fts(conn, recording_id)
    finally:
        conn.close()


# ── driver ──────────────────────────────────────────────────────────────────

async def run_one(services) -> str | None:
    """Process one stage of the oldest runnable recording. Returns the stage name or None."""
    settings = runtime.settings_of(services)
    conn = runtime.db(services)
    try:
        job = _next_job(conn, services, settings)
    finally:
        conn.close()
    if job is None:
        return None
    recording_id, state = int(job["id"]), str(job["state"])
    _claim(services, recording_id)
    try:
        if state == "pending":
            _stage_transcribe(services, recording_id)
        elif state == "diarize":
            _stage_diarize(services, recording_id)
        else:
            await _stage_tag(services, recording_id)
        _clear_claim(services, recording_id)
        return state
    except Exception as exc:  # noqa: BLE001 - every stage failure is recorded on the record
        _fail(services, recording_id, state, exc)
        return state


def process_now(services, recording_id: int) -> None:
    """Synchronously run the transcribe and diarize stages of one recording (for voice-sample
    enrolment and naming). The main-model tag stage is left to the worker."""
    conn = runtime.db(services)
    try:
        row = conn.execute("SELECT state FROM recordings WHERE id=?", (recording_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return
    state = str(row["state"])
    if state == "pending":
        _stage_transcribe(services, recording_id)
        state = "diarize"
    if state == "diarize":
        _stage_diarize(services, recording_id)


def reset_failed(services) -> int:
    """Put failed recordings (and stale claims) back to the stage they failed at."""
    conn = runtime.db(services)
    try:
        with conn:
            cur = conn.execute(
                "UPDATE recordings SET"
                " state=CASE stage WHEN 'diarize' THEN 'diarize' WHEN 'tag' THEN 'tag' ELSE 'pending' END,"
                " attempts=0, error='', stage='', claimed_at=NULL"
                " WHERE state='failed' OR (claimed_at IS NOT NULL AND claimed_at < ?"
                " AND state IN ('pending','diarize','tag'))",
                (time.time() - CLAIM_STALE_S,),
            )
            return cur.rowcount
    finally:
        conn.close()
