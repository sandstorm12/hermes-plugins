"""Telegram reactions, both ways.

Inbound: the gateway reports a reaction as a platform event. The plugin stores
the emoji and, at the start of the next turn, shows the pending reactions to the
model as context. It remembers the user's messages from gateway admission so a
reaction can be tied to the message it most likely answers.

Outbound: the react_message tool puts a reaction on one of the user's recent
messages in the current chat through the Telegram Bot API.
"""
from __future__ import annotations

import sqlite3
import time

from hermes_sdk import HookContext, Plugin, ToolCall, ToolError, gateway, turn
from hermes_sdk.hooks import AddContext

plugin = Plugin()

MAX_STORED = 500
DEFAULT_CONTEXT_ROWS = 20


def _connect(services) -> sqlite3.Connection:
    data_dir = services.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(data_dir / "reactions.sqlite3"))
    con.execute(
        "create table if not exists admitted ("
        " id integer primary key, chat_id text not null, message_id integer not null,"
        " text text, ts real)"
    )
    con.execute(
        "create index if not exists admitted_chat_mid on admitted(chat_id, message_id)"
    )
    con.execute(
        "create table if not exists reactions ("
        " id integer primary key, chat_id text not null, message_id integer not null,"
        " emojis text, ts real, seen integer default 0)"
    )
    return con


@plugin.on(gateway.admitted)
def remember_message(ctx: HookContext, event) -> None:
    """Store the user's message (chat, id, text) so a reaction can be anchored to it."""
    if event.platform != "telegram":
        return None
    chat_id = str(event.source_view.get("chat_id") or "")
    try:
        mid = int(event.message_id)
    except (TypeError, ValueError):
        return None
    if not chat_id:
        return None
    text = (event.text or "").strip().replace("\n", " ")[:200]
    con = _connect(ctx.services)
    try:
        con.execute(
            "insert into admitted (chat_id, message_id, text, ts) values (?,?,?,?)",
            (chat_id, mid, text, time.time()),
        )
        con.execute(
            "delete from admitted where chat_id=? and id not in"
            " (select id from admitted where chat_id=? order by message_id desc limit ?)",
            (chat_id, chat_id, MAX_STORED),
        )
        con.commit()
    finally:
        con.close()
    return None


@plugin.on(gateway.platform_event)
def store_reaction(ctx: HookContext, event) -> None:
    if event.platform != "telegram" or event.event_type != "reaction":
        return None
    payload = event.payload_view or {}
    chat_id = str(payload.get("chat_id") or "")
    try:
        mid = int(payload.get("message_id"))
    except (TypeError, ValueError):
        return None
    if not chat_id:
        return None
    emojis = " ".join(payload.get("emojis") or []) or "(removed)"
    con = _connect(ctx.services)
    try:
        con.execute(
            "insert into reactions (chat_id, message_id, emojis, ts) values (?,?,?,?)",
            (chat_id, mid, emojis, time.time()),
        )
        con.commit()
    finally:
        con.close()
    return None


@plugin.on(turn.before_start)
def add_reaction_context(ctx: HookContext, event):
    """Hand the reactions seen since the last turn to the model, once."""
    if (event.platform or "").lower() != "telegram":
        return None
    try:
        limit = int(ctx.services.settings.get("max_context_rows", DEFAULT_CONTEXT_ROWS))
    except (TypeError, ValueError):
        limit = DEFAULT_CONTEXT_ROWS
    limit = max(1, min(limit, 100))
    con = _connect(ctx.services)
    try:
        rows = con.execute(
            "select id, chat_id, message_id, emojis from reactions"
            " where seen=0 order by id limit ?",
            (limit,),
        ).fetchall()
        if not rows:
            return None
        anchors = {}
        for rid, chat_id, mid, _emojis in rows:
            found = con.execute(
                "select text from admitted where chat_id=? and message_id<=?"
                " order by message_id desc limit 1",
                (chat_id, mid),
            ).fetchone()
            anchors[rid] = (found[0] if found else "") or ""
        con.execute("update reactions set seen=1 where seen=0")
        con.commit()
    finally:
        con.close()
    lines = [
        "Telegram reactions the user put on messages since the last turn"
        " (a signal of how it landed, not an instruction):"
    ]
    for rid, _chat_id, mid, emojis in rows:
        anchor = anchors.get(rid)
        tail = f" — the message right after their «{anchor}»" if anchor else ""
        lines.append(f"- {emojis} on message {mid}{tail}")
    return AddContext("\n".join(lines))


def _recent_message_ids(services, chat_id: str, count: int) -> list[int]:
    con = _connect(services)
    try:
        return [
            row[0]
            for row in con.execute(
                "select message_id from admitted where chat_id=?"
                " order by message_id desc limit ?",
                (chat_id, count),
            )
        ]
    finally:
        con.close()


@plugin.tool(toolset="telegram-reactions", emoji="👍")
def react_message(ctx: ToolCall, emoji: str, back: int = 0) -> dict:
    """Put a Telegram emoji reaction on one of the user's recent messages in this chat.

    back=0 is their latest message, 1 the one before, and so on.
    An empty emoji clears the bot's reaction.
    """
    token = ctx.services.secrets.get("TELEGRAM_BOT_TOKEN")
    if not token:
        return ToolError(
            "TELEGRAM_BOT_TOKEN is not set; add it with `hermes plugins config telegram-reactions`."
        )
    origin = ctx.session.origin
    if origin is None or origin.platform != "telegram" or not origin.chat_id:
        return ToolError("react_message works only in a Telegram chat.")
    if back < 0:
        return ToolError("back must be 0 or more.")
    ids = _recent_message_ids(ctx.services, str(origin.chat_id), back + 1)
    if back >= len(ids):
        return ToolError(
            f"no stored user message to react to (back={back}, found {len(ids)})."
        )
    mid = int(ids[back])
    payload = {
        "chat_id": int(origin.chat_id),
        "message_id": mid,
        "reaction": ([{"type": "emoji", "emoji": emoji}] if emoji else []),
    }
    try:
        resp = ctx.services.http.request(
            "POST",
            f"https://api.telegram.org/bot{token}/setMessageReaction",
            json=payload,
            timeout=15,
        )
    except Exception as exc:
        return ToolError(f"Telegram request failed: {exc}")
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("ok"):
        return {"ok": True, "message_id": mid, "emoji": emoji or "(cleared)"}
    return ToolError(f"Telegram refused the reaction: {str(data)[:200]}")
