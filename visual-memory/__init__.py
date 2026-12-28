"""Visual memory — a Hermes plugin.

Remember images with the people, places, objects and scenes in them, and recall
them later: local face recognition, places, object sightings, main-model tagging.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from pathlib import Path

from hermes_sdk import CliArgument, CliResult, HookContext, Plugin, ToolCall, ToolError
from hermes_sdk.hooks import AddContext, ToolFinished, TurnInput, tool, turn
from pydantic import BaseModel

from . import core, embeddings, faces, runtime, scanner, tagging

logger = logging.getLogger(__name__)

plugin = Plugin()


class ObjectInput(BaseModel):
    """One object seen in the image: a name, where it is, optional box."""

    name: str
    where: str = ""
    box: list[int] | None = None


def _err(exc: Exception) -> ToolError:
    return ToolError(str(exc) or exc.__class__.__name__)


# ── tools ───────────────────────────────────────────────────────────────────


@plugin.tool(toolset="visual-memory", emoji="🖼️", summary="Store an image in visual memory")
def visual_remember(
    ctx: ToolCall,
    path: str,
    note: str = "",
    people: list[str] | None = None,
    place: str = "",
    taken_at: str = "",
    caption: str = "",
    objects: list[ObjectInput] | None = None,
    activity: str = "",
    mood: str = "",
    mood_confidence: float | None = None,
    tags: list[str] | None = None,
) -> dict:
    """Remember an image by its local file path. Copies it into the visual-memory library
    (deduplicated by content hash), detects faces and tries to name them, links people and a
    place, and queues a background tagging pass (caption, objects, activity, mood, tags) with
    the main model. If you have already seen the image, pass `caption`, `objects`, `activity`,
    `mood`, `mood_confidence` and `tags` yourself to skip that call. Returns the image record
    with id, path, people, faces (matched or unnamed) and whether tagging is pending.
    """
    try:
        objs = None
        if objects:
            objs = [o.model_dump() for o in objects]
        return core.remember_image(
            ctx.services, path, source="manual", note=note, place=place, people=people,
            taken_at=taken_at, caption=caption, objects=objs, activity=activity, mood=mood,
            tags=tags, mood_confidence=mood_confidence,
        )
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="🔎", summary="Search visual memory")
def visual_search(
    ctx: ToolCall,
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
    """Search remembered images. `query` matches captions, notes, names, object labels and tags
    (full text). Filters: `person` (name or alias), `place` (name or alias; includes its child
    places), `activity` (sitting, walking, cooking, eating, sleeping, at the laptop, on the
    phone, in the bathroom, other), `mood` (calm, happy, tired, focused, stressed, neutral),
    `tag` (a free tag value), `since`/`before` (YYYY-MM-DD or YYYY-MM-DD HH:MM). Newest first.
    Each hit carries id, when, caption, people, place, activity/mood, objects, tags and the
    local image path (open it with vision_analyze). With `embeddings: on` a plain text query
    also adds semantic (meaning) matches after the word matches.
    """
    try:
        return core.search_images(
            ctx.services, query=query, person=person, place=place, activity=activity, mood=mood,
            tag=tag, since=since, before=before, limit=limit,
        )
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="📊", summary="Summary of visual memory over a time range")
def visual_summary(ctx: ToolCall, since: str = "", before: str = "", place: str = "") -> dict:
    """Count what visual memory holds for a time window (YYYY-MM-DD or YYYY-MM-DD HH:MM, both
    optional): images, people seen, places, activities, apparent moods (with average confidence),
    top tags and objects, plus a few sample image ids. Narrow with `place` (name or alias,
    includes its child places). Use for "what did I do yesterday", "how was this week".
    """
    try:
        return core.summary(ctx.services, since=since, before=before, place=place)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="🗓️", summary="Day-by-day timeline of remembered images")
def visual_timeline(ctx: ToolCall, since: str = "", before: str = "", limit: int = 14) -> dict:
    """Images grouped by day (newest first, at most `limit` days): date, count, up to three
    captions with image ids, the places and the people of that day. Optional `since`/`before`
    (YYYY-MM-DD or YYYY-MM-DD HH:MM) bound the range.
    """
    try:
        return core.timeline(ctx.services, since=since, before=before, limit=limit)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="🖼️", summary="Show one remembered image")
def visual_show(ctx: ToolCall, image_id: int) -> dict:
    """Return the full visual-memory record of one image (id, when, caption, people, faces,
    place, objects, activity, mood, tags, note, local path) so you can open it.
    """
    conn = runtime.db(ctx.services)
    try:
        record = core.image_record(conn, ctx.services, int(image_id))
        if record is None:
            return ToolError(f"no image with id {image_id}")
        return record
    finally:
        conn.close()


@plugin.tool(toolset="visual-memory", emoji="🧑", summary="Name a face in a remembered image")
def visual_name_face(ctx: ToolCall, image_id: int, name: str, face_id: int | None = None) -> dict:
    """Give a detected face a person's name. Without `face_id` it picks the first unnamed face
    on the image. Creates the person when new, links the face to them and keeps its embedding
    so later photos of that face are recognised.
    """
    try:
        return core.name_face(ctx.services, image_id, name, face_id=face_id)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="🏷️", summary="Fix an image's tags by hand")
def visual_tag(
    ctx: ToolCall,
    image_id: int,
    activity: str = "",
    mood: str = "",
    mood_confidence: float | None = None,
    tags_add: list[str] | None = None,
    tags_remove: list[str] | None = None,
    place: str = "",
    people_add: list[str] | None = None,
    note: str | None = None,
) -> dict:
    """Edit one image's tags directly: set `activity` (replaces the current value), set `mood`
    (replaces, with optional `mood_confidence`), add or remove free `tags`, set its `place`,
    add `people`, or replace the `note`. Returns the updated record.
    """
    try:
        return core.tag_image(
            ctx.services, image_id, activity=activity, mood=mood, mood_confidence=mood_confidence,
            tags_add=tags_add, tags_remove=tags_remove, place=place, people_add=people_add, note=note,
        )
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="📍", summary="Where an object was last seen")
def visual_last_seen(ctx: ToolCall, object: str, place: str = "", before: str = "", limit: int = 3) -> dict:
    """Answer "where did I last see my cup?": newest object sightings first. Returns each
    sighting's date, place, the where-phrase from the tagging pass, image id, caption and
    local image path. Optional `place` and `before` (YYYY-MM-DD) narrow it; `limit` defaults to 3.
    """
    try:
        return core.last_seen(ctx.services, object, place=place, before=before, limit=limit)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="🧑", summary="People in visual memory")
def visual_person(
    ctx: ToolCall,
    action: str = "list",
    name: str = "",
    photo: str = "",
    description: str = "",
) -> dict:
    """Manage people. action "list" lists people with their reference-face and image counts;
    "get" shows one person (needs `name`) with recent images; "add" creates or updates a person
    (needs `name`; `description` optional) and, when `photo` is a local image path, stores that
    photo and uses its best face as a recognition reference for them.
    """
    try:
        return core.person_cmd(ctx.services, action=action, name=name, photo=photo, description=description)
    except ValueError as exc:
        return _err(exc)


@plugin.tool(toolset="visual-memory", emoji="📍", summary="Places in visual memory")
def visual_place(
    ctx: ToolCall,
    action: str = "list",
    name: str = "",
    kind: str = "",
    parent: str = "",
    lat: float | None = None,
    lon: float | None = None,
    radius_m: float | None = None,
    description: str = "",
) -> dict:
    """Manage places. action "list" lists places; "get" shows one place (needs `name`);
    "add" creates or updates a place (needs `name`): `kind` is "room" (the default for a new
    place) or "geo"; on an existing place pass `kind` only to change it. `parent` is a parent
    place name (e.g. Home), `lat`/`lon`/`radius_m` a geo place, `description` free text.
    """
    try:
        return core.place_cmd(
            ctx.services, action=action, name=name, kind=kind, parent=parent, lat=lat, lon=lon,
            radius_m=radius_m, description=description,
        )
    except ValueError as exc:
        return _err(exc)


# ── hooks ───────────────────────────────────────────────────────────────────


@plugin.on(turn.before_start)
def _remember_turn_context(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Keep this profile's turn context for the tagging worker, and recall named things.

    A multiplexed gateway installs the profile's secret scope for a turn; the
    worker runs outside one and needs that scope to reach the main model.
    Keyed by the profile's data directory, so profiles never share a scope.
    A person, place or object from the user's message that visual memory knows
    gets one data line appended to the message (AddContext).
    """
    try:
        runtime.set_turn_context(runtime.home_key(ctx.services), contextvars.copy_context())
    except Exception:
        pass
    try:
        line = core.recall_line(ctx.services, event.user_message)
    except Exception:  # recall must never break a turn
        logger.debug("visual-memory: recall failed", exc_info=True)
        line = ""
    if line:
        return AddContext(line)
    return None


@plugin.on(tool.finished)
def _remember_what_the_agent_sees(ctx: HookContext, event: ToolFinished) -> None:
    """Queue a local image that vision_analyze read successfully and the read policy permits;
    the worker remembers it (source "seen").

    Only a cheap queue insert happens here: hashing, thumbnails, ONNX and DB work run in the worker.
    """
    if event.tool_name != "vision_analyze" or event.status != "ok":
        return
    args = event.args or {}
    image_url = args.get("image_url")
    if not isinstance(image_url, str) or not image_url:
        return
    if image_url.startswith(("http://", "https://", "data:")):
        return
    path = Path(image_url).expanduser().resolve()
    try:
        if ctx.services.policy.check_read(str(path)):
            return
    except Exception:  # fail closed: no policy answer means no capture
        return
    if not path.is_file():
        return
    try:
        scanner.enqueue_path(ctx.services, str(path), source="seen")
    except Exception:  # an observation must never break the tool call
        logger.debug("visual-memory: could not queue %s", path, exc_info=True)


# ── CLI ─────────────────────────────────────────────────────────────────────


@plugin.cli_command("visual-memory status", description="Show visual-memory counts and state")
def _cli_status(ctx, args) -> str:
    info = core.status(ctx.services)
    lines = [
        f"data dir        {info['data_dir']}",
        f"images          {info['images']}  (pending tags {info['pending_tags']})",
        f"people          {info['people']}",
        f"places          {info['places']}",
        f"objects         {info['objects']}",
        f"faces           {info['faces']}  (unnamed {info['unnamed_faces']})",
        f"face models     {'ready' if info['models_ready'] else 'missing — run: visual-memory fetch-models'}",
        f"auto tag        {info['auto_tag']}",
        f"scan dirs       {', '.join(info['scan_dirs']) or '(none)'}",
    ]
    return "\n".join(lines)


@plugin.cli_command("visual-memory fetch-models", description="Download the face-recognition models (buffalo_l archive ~289 MB, keeps ~180 MB)")
def _cli_fetch_models(ctx, args) -> "str | CliResult":
    target = runtime.data_dir(ctx.services) / "models"
    try:
        return faces.fetch_models(target, log=lambda line: ctx.echo(line))
    except Exception as exc:
        return CliResult(str(exc), 1)


@plugin.cli_command("visual-memory scan", description="Scan the configured scan_dirs for new images")
def _cli_scan(ctx, args) -> str:
    added = scanner.scan_once(ctx.services)
    return f"Scanned: {added} new image(s) remembered"


@plugin.cli_command("visual-memory retag", description="Retry images whose tagging failed")
def _cli_retag(ctx, args) -> str:
    count = tagging.reset_failed(ctx.services)
    return f"Re-queued {count} image(s) for tagging"


# ── setup and background worker ─────────────────────────────────────────────


async def _worker(services) -> None:
    """Scan capture dirs, remember queued images, tag and embed pending images."""
    while True:
        try:
            settings = runtime.settings_of(services)
            if runtime.capture_dirs(services):
                await asyncio.to_thread(scanner.scan_once, services)
            await asyncio.to_thread(scanner.drain_pending_paths, services)
            did = False
            if settings.auto_tag:
                did = await tagging.run_one(services)
            if settings.embeddings:
                await asyncio.to_thread(embeddings.embed_pending, services)
            if did:
                await asyncio.sleep(60.0 / settings.tag_max_per_min)
                continue
            await asyncio.sleep(8.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("visual-memory worker error", exc_info=True)
            await asyncio.sleep(60.0)


@plugin.setup
def _setup(ctx) -> None:
    runtime.data_dir(ctx.services)
    conn = runtime.db(ctx.services)
    conn.close()
    ctx.spawn(_worker(ctx.services), "visual-memory-worker")


plugin.skill("visual-memory", "skills/visual-memory/SKILL.md", "How to use the visual memory tools")
