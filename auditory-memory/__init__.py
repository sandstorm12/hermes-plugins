"""Auditory memory — a Hermes plugin.

Remember recordings with their transcript, speakers, sound events and place, and recall
them later: local speech-to-text (faster-whisper), local speaker recognition (sherpa-onnx
pyannote segmentation + 3D-Speaker voice embeddings), local AudioSet sound tagging and
main-model captioning.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from pathlib import Path

from hermes_sdk import CliResult, HookContext, Plugin, ToolCall, ToolError
from hermes_sdk.hooks import AddContext, TurnInput, turn

from . import core, embeddings, runtime, scanner, sounds, tagging, transcribe, voices

logger = logging.getLogger(__name__)

plugin = Plugin()


def _err(exc: Exception) -> ToolError:
    return ToolError(str(exc) or exc.__class__.__name__)


# ── tools ───────────────────────────────────────────────────────────────────


@plugin.tool(toolset="auditory-memory", emoji="🎙️", summary="Store a recording in auditory memory")
def audio_remember(
    ctx: ToolCall,
    path: str,
    note: str = "",
    people: list[str] | None = None,
    place: str = "",
    recorded_at: str = "",
    caption: str = "",
    kind: str = "",
    tags: list[str] | None = None,
    transcript: str = "",
) -> dict:
    """Remember an audio recording by its local file path. Copies it into the auditory-memory
    library (deduplicated by content hash), links people and a place, and queues the pipeline:
    transcription (whisper), speaker turns and voice matching, sound events and a main-model
    caption. If you already have the words (e.g. a voice note Hermes transcribed), pass
    `transcript` to skip speech-to-text. Returns the recording record: id, duration, state
    (pending | diarize | tag | done | failed), speakers, people, place and transcript.
    """
    try:
        return core.remember_recording(
            ctx.services, path, source="manual", note=note, place=place, people=people,
            recorded_at=recorded_at, caption=caption, kind=kind, tags=tags, transcript=transcript,
        )
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="🔎", summary="Search auditory memory")
def audio_search(
    ctx: ToolCall,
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
    """Search remembered recordings. `query` matches transcripts, captions, notes, names, tags
    and sound labels (full text). Filters: `person` (name or alias on the recording), `place`
    (name or alias; includes its child places), `kind` (voice_note, conversation, meeting, call,
    ambient, music, other), `tag` (a free tag), `sound` (a sound event such as "music", "bell",
    "water"), `since`/`before` (YYYY-MM-DD or YYYY-MM-DD HH:MM). Newest first. Each hit carries
    id, when, duration, kind, caption, people, place, tags, sounds, a transcript excerpt and
    the local audio path. With `embeddings: on` a plain text query also adds semantic matches.
    """
    try:
        return core.search_recordings(
            ctx.services, query=query, person=person, place=place, kind=kind, tag=tag, sound=sound,
            since=since, before=before, limit=limit,
        )
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="🎧", summary="Show one remembered recording")
def audio_show(ctx: ToolCall, recording_id: int) -> dict:
    """Return the full auditory-memory record of one recording: id, when, duration, kind,
    caption, note, people, place, tags, sound events, speakers (with match confidence),
    the transcript with time-stamped segments and speaker, state and local audio path.
    """
    conn = runtime.db(ctx.services)
    try:
        record = core.recording_record(conn, ctx.services, int(recording_id))
        if record is None:
            return ToolError(f"no recording with id {recording_id}")
        return record
    finally:
        conn.close()


@plugin.tool(toolset="auditory-memory", emoji="🧑", summary="Name a voice in a remembered recording")
def audio_name_voice(ctx: ToolCall, recording_id: int, name: str, speaker_id: int | None = None) -> dict:
    """Give a diarized speaker in a recording a person's name. Without `speaker_id` it picks the
    first unnamed speaker on the recording. Creates the person when new, links the speaker and
    their transcript segments to them and keeps the voice embedding so later recordings of that
    voice are recognised.
    """
    try:
        return core.name_voice(ctx.services, recording_id, name, speaker_id=speaker_id)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="🏷️", summary="Fix a recording's fields by hand")
def audio_tag(
    ctx: ToolCall,
    recording_id: int,
    kind: str = "",
    tags_add: list[str] | None = None,
    tags_remove: list[str] | None = None,
    place: str = "",
    people_add: list[str] | None = None,
    note: str | None = None,
    caption: str | None = None,
) -> dict:
    """Edit one recording directly: set `kind` (voice_note, conversation, meeting, call, ambient,
    music, other), add or remove free `tags`, set its `place`, add `people`, or replace the
    `note` / `caption`. Returns the updated record.
    """
    try:
        return core.tag_recording(
            ctx.services, recording_id, kind=kind, tags_add=tags_add, tags_remove=tags_remove,
            place=place, people_add=people_add, note=note, caption=caption,
        )
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="👂", summary="When something was last heard")
def audio_last_heard(
    ctx: ToolCall,
    sound: str = "",
    person: str = "",
    place: str = "",
    before: str = "",
    limit: int = 3,
) -> dict:
    """Answer "when did I last hear the doorbell / music / Morteza's voice?": newest recordings
    first. Pass `sound` (a sound-event label, e.g. "music", "laughter", "bell") and/or `person`
    (name or alias). Optional `place` and `before` (YYYY-MM-DD) narrow it; `limit` defaults to 3.
    Each hit carries when, recording id, place, caption, a transcript snippet and the audio path.
    """
    try:
        return core.last_heard(ctx.services, sound=sound, person=person, place=place, before=before, limit=limit)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="🧑", summary="People in auditory memory")
def audio_person(
    ctx: ToolCall,
    action: str = "list",
    name: str = "",
    voice_sample: str = "",
    description: str = "",
) -> dict:
    """Manage people. action "list" lists people with their voice-reference and recording counts;
    "get" shows one person (needs `name`) with recent recordings; "add" creates or updates a
    person (needs `name`; `description` optional) and, when `voice_sample` is a local audio path,
    stores that recording and uses its main speaker as a voice-recognition reference for them.
    """
    try:
        return core.person_cmd(ctx.services, action=action, name=name, voice_sample=voice_sample,
                               description=description)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="📍", summary="Places in auditory memory")
def audio_place(
    ctx: ToolCall,
    action: str = "list",
    name: str = "",
    parent: str = "",
    description: str = "",
) -> dict:
    """Manage places. action "list" lists places; "get" shows one place (needs `name`) with its
    recent recordings; "add" creates or updates a place (needs `name`): `parent` is a parent
    place name (e.g. Home), `description` free text.
    """
    try:
        return core.place_cmd(ctx.services, action=action, name=name, parent=parent, description=description)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="📊", summary="Summary of auditory memory over a time range")
def audio_summary(ctx: ToolCall, since: str = "", before: str = "", place: str = "") -> dict:
    """Count what auditory memory holds for a time window (YYYY-MM-DD or YYYY-MM-DD HH:MM, both
    optional): recordings, total duration, people heard, places, kinds, top sound events and
    tags, plus a few sample recording ids. Narrow with `place`. Use for "what did I listen to
    yesterday", "how long were my recordings this week".
    """
    try:
        return core.summary(ctx.services, since=since, before=before, place=place)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="auditory-memory", emoji="🗓️", summary="Day-by-day timeline of remembered recordings")
def audio_timeline(ctx: ToolCall, since: str = "", before: str = "", limit: int = 14) -> dict:
    """Recordings grouped by day (newest first, at most `limit` days): date, count, total
    duration, up to three (time, caption) entries with recording ids, the places and the people
    of that day. Optional `since`/`before` (YYYY-MM-DD or YYYY-MM-DD HH:MM) bound the range.
    """
    try:
        return core.timeline(ctx.services, since=since, before=before, limit=limit)
    except ValueError as exc:
        return _err(exc)


# ── hooks ───────────────────────────────────────────────────────────────────


@plugin.on(turn.before_start)
def _remember_turn_context(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Keep this profile's turn context for the tagging worker, and recall named things.

    A multiplexed gateway installs the profile's secret scope for a turn; the worker runs
    outside one and needs that scope to reach the main model. Keyed by the profile's data
    directory, so profiles never share a scope. A person, place or sound from the user's
    message that auditory memory knows gets one data line appended (AddContext).
    """
    try:
        runtime.set_turn_context(runtime.home_key(ctx.services), contextvars.copy_context())
    except Exception:
        pass
    try:
        line = core.recall_line(ctx.services, event.user_message)
    except Exception:  # recall must never break a turn
        logger.debug("auditory-memory: recall failed", exc_info=True)
        line = ""
    if line:
        return AddContext(line)
    return None


# ── CLI ─────────────────────────────────────────────────────────────────────


@plugin.cli_command("auditory-memory status", description="Show auditory-memory counts and state")
def _cli_status(ctx, args) -> str:
    info = core.status(ctx.services)
    models = info["models_ready"]
    lines = [
        f"data dir        {info['data_dir']}",
        f"recordings      {info['recordings']}  (pending {info['pending']}, failed {info['failed']})",
        f"segments        {info['segments']}",
        f"speakers        {info['speakers']}  (unnamed {info['unnamed_speakers']})",
        f"people          {info['people']}",
        f"places          {info['places']}",
        f"whisper model   {info['whisper_model']}  {'ready' if models['whisper'] else 'missing'}",
        f"speaker models  {'ready' if models['speakers'] else 'missing'}",
        f"sound model     {'ready' if models['sounds'] else 'missing'}",
        f"auto tag        {info['auto_tag']}",
        f"scan dirs       {', '.join(info['scan_dirs']) or '(none)'}",
    ]
    missing = [name for name, ok in models.items() if not ok]
    if missing:
        lines.append("run: hermes auditory-memory fetch-models  (missing: " + ", ".join(missing) + ")")
    return "\n".join(lines)


@plugin.cli_command(
    "auditory-memory fetch-models",
    description="Download the speech, speaker and sound-tagging models (whisper, CAM++/pyannote, AudioSet tagger)",
)
def _cli_fetch_models(ctx, args) -> "str | CliResult":
    settings = runtime.settings_of(ctx.services)
    models = runtime.data_dir(ctx.services) / "models"
    lines: list[str] = []
    try:
        lines.append(transcribe.fetch_model(models, settings.whisper_model, log=lambda m: ctx.echo(m)))
        lines.append(voices.fetch_models(models, log=lambda m: ctx.echo(m)))
        lines.append(sounds.fetch_models(models, log=lambda m: ctx.echo(m)))
    except Exception as exc:
        return CliResult(str(exc), 1)
    return "\n".join(lines)


@plugin.cli_command("auditory-memory scan", description="Scan the configured scan_dirs and the audio cache for new recordings")
def _cli_scan(ctx, args) -> str:
    added = scanner.scan_once(ctx.services)
    return f"Scanned: {added} new recording(s) remembered"


@plugin.cli_command("auditory-memory retag", description="Retry recordings whose processing failed")
def _cli_retag(ctx, args) -> str:
    count = tagging.reset_failed(ctx.services)
    return f"Re-queued {count} recording(s) for processing"


# ── setup and background worker ─────────────────────────────────────────────


async def _worker(services) -> None:
    """Scan capture dirs, remember queued audio, and run the transcribe → diarize → tag pipeline."""
    while True:
        try:
            settings = runtime.settings_of(services)
            if runtime.capture_dirs(services):
                await asyncio.to_thread(scanner.scan_once, services)
            await asyncio.to_thread(scanner.drain_pending_paths, services)
            stage = await tagging.run_one(services)
            if settings.embeddings:
                await asyncio.to_thread(embeddings.embed_pending, services)
            if stage == "tag":
                await asyncio.sleep(60.0 / settings.tag_max_per_min)
                continue
            if stage:
                await asyncio.sleep(0.5)
                continue
            await asyncio.sleep(8.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("auditory-memory worker error", exc_info=True)
            await asyncio.sleep(60.0)


@plugin.setup
def _setup(ctx) -> None:
    runtime.data_dir(ctx.services)
    conn = runtime.db(ctx.services)
    conn.close()
    ctx.spawn(_worker(ctx.services), "auditory-memory-worker")


plugin.skill("auditory-memory", "skills/auditory-memory/SKILL.md", "How to use the auditory memory tools")
