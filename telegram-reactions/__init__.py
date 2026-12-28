"""Telegram reactions, both ways.

Inbound: the gateway reports a reaction as a platform event. The plugin stores
the emoji, scoped to the serving profile (the Telegram account), the chat and
the topic, and at the start of the next turn in that same account, chat and
topic shows the pending reactions to the model as context. It remembers the
user's messages from gateway admission so a reaction can be tied to the message
it most likely answers. Telegram reaction updates carry no topic id: a reaction
is attributed to a topic only through an admitted row for the reacted message
itself, and is skipped in a chat with topics when the target was not admitted.
Both retention limits are enforced on every connect, so idle chats expire too.

Outbound: the react_message tool puts a reaction on one of the user's recent
messages in the current chat and topic through the Telegram Bot API.
"""
from __future__ import annotations

import sqlite3
import time

from hermes_sdk import HookContext, Plugin, ToolCall, ToolError, gateway, turn
from hermes_sdk.hooks import AddContext

plugin = Plugin()

MAX_STORED = 500              # admitted rows kept per account/chat/topic
MAX_EXCERPTS = 100            # admitted rows that may keep the message text
EXCERPT_TTL = 7 * 24 * 3600   # seconds a message excerpt is kept without a reaction
MAX_REACTIONS = 200           # reaction rows kept per account/chat/topic
REACTION_TTL = 14 * 24 * 3600  # seconds a reaction is kept, seen or not
DEFAULT_CONTEXT_ROWS = 20

ADMITTED_DDL = (
    "create table if not exists admitted ("
    " id integer primary key, account text not null, chat_id text not null,"
    " thread_id text not null default '', message_id integer not null,"
    " text text, ts real)"
)
REACTIONS_DDL = (
    "create table if not exists reactions ("
    " id integer primary key, account text not null, chat_id text not null,"
    " thread_id text not null default '', message_id integer not null,"
    " emojis text, ts real, seen integer default 0)"
)


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f"pragma table_info({table})")}


def _connect(services) -> sqlite3.Connection:
    data_dir = services.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(data_dir / "reactions.sqlite3"))
    for table, ddl in (("admitted", ADMITTED_DDL), ("reactions", REACTIONS_DDL)):
        cols = _columns(con, table)
        if cols and "account" not in cols:
            # Rows from the earlier unscoped schema cannot be attributed to an
            # account, chat and topic, so they are dropped instead of leaking
            # across chats.
            con.execute(f"drop table {table}")
            con.execute(f"drop index if exists {table}_chat_mid")
        con.execute(ddl)
    con.execute(
        "create index if not exists admitted_scope"
        " on admitted(account, chat_id, thread_id, message_id)"
    )
    con.execute(
        "create index if not exists reactions_scope"
        " on reactions(account, chat_id, thread_id, seen)"
    )
    con.execute("create index if not exists admitted_ts on admitted(ts)")
    con.execute("create index if not exists reactions_ts on reactions(ts)")
    _expire(con)
    con.commit()
    return con


def _expire(con: sqlite3.Connection) -> None:
    """Enforce both TTLs across every scope, including chats with no new activity.

    Runs on every connect, so a row in an idle chat is still expired as soon as
    the plugin touches any other chat or account.
    """
    now = time.time()
    con.execute(
        "update admitted set text=null where text is not null and ts < ?",
        (now - EXCERPT_TTL,),
    )
    con.execute("delete from reactions where ts < ?", (now - REACTION_TTL,))


def _account(services) -> str:
    """The serving profile: one Telegram bot token per profile."""
    return str(services.profile)


def _prune_admitted(con: sqlite3.Connection, account: str, chat_id: str, thread_id: str) -> None:
    scope = (account, chat_id, thread_id)
    con.execute(
        "delete from admitted where account=? and chat_id=? and thread_id=?"
        " and id not in (select id from admitted where account=? and chat_id=?"
        " and thread_id=? order by message_id desc limit ?)",
        (*scope, *scope, MAX_STORED),
    )
    con.execute(
        "update admitted set text=null where account=? and chat_id=? and thread_id=?"
        " and text is not null and ts < ?",
        (*scope, time.time() - EXCERPT_TTL),
    )
    con.execute(
        "update admitted set text=null where account=? and chat_id=? and thread_id=?"
        " and text is not null and id not in (select id from admitted where account=?"
        " and chat_id=? and thread_id=? order by message_id desc limit ?)",
        (*scope, *scope, MAX_EXCERPTS),
    )


def _prune_reactions(con: sqlite3.Connection, account: str, chat_id: str, thread_id: str) -> None:
    scope = (account, chat_id, thread_id)
    con.execute(
        "delete from reactions where account=? and chat_id=? and thread_id=?"
        " and (ts < ? or id not in (select id from reactions where account=?"
        " and chat_id=? and thread_id=? order by id desc limit ?))",
        (*scope, time.time() - REACTION_TTL, *scope, MAX_REACTIONS),
    )


@plugin.on(gateway.admitted)
def remember_message(ctx: HookContext, event) -> None:
    """Store the user's message (chat, topic, id, text) so a reaction can be anchored to it."""
    if event.platform != "telegram":
        return None
    source = event.source_view or {}
    chat_id = str(source.get("chat_id") or "")
    thread_id = str(source.get("thread_id") or "")
    try:
        mid = int(event.message_id)
    except (TypeError, ValueError):
        return None
    if not chat_id:
        return None
    account = _account(ctx.services)
    text = (event.text or "").strip().replace("\n", " ")[:200] or None
    con = _connect(ctx.services)
    try:
        con.execute(
            "insert into admitted (account, chat_id, thread_id, message_id, text, ts)"
            " values (?,?,?,?,?,?)",
            (account, chat_id, thread_id, mid, text, time.time()),
        )
        _prune_admitted(con, account, chat_id, thread_id)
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
    account = _account(ctx.services)
    thread_id = str(payload.get("thread_id") or "")
    emojis = " ".join(payload.get("emojis") or []) or "(removed)"
    con = _connect(ctx.services)
    try:
        if not thread_id:
            # Telegram reaction updates carry no topic id. Trust only a verified
            # mapping from the reacted message itself to a topic: an admitted
            # row for this exact message id in this chat. If the target was not
            # admitted and this chat has topics (a forum), the event is
            # uncertain: skip it rather than borrowing a neighbour message's
            # topic, since replies interleave and the nearest earlier admitted
            # message can belong to a different topic.
            target = con.execute(
                "select thread_id from admitted where account=? and chat_id=?"
                " and message_id=? order by id desc limit 1",
                (account, chat_id, mid),
            ).fetchone()
            if target is not None:
                thread_id = target[0] or ""
            elif con.execute(
                "select 1 from admitted where account=? and chat_id=?"
                " and thread_id<>'' limit 1",
                (account, chat_id),
            ).fetchone():
                return None
            else:
                thread_id = ""
        con.execute(
            "insert into reactions (account, chat_id, thread_id, message_id, emojis, ts)"
            " values (?,?,?,?,?,?)",
            (account, chat_id, thread_id, mid, emojis, time.time()),
        )
        _prune_reactions(con, account, chat_id, thread_id)
        con.commit()
    finally:
        con.close()
    return None


@plugin.on(turn.before_start)
def add_reaction_context(ctx: HookContext, event):
    """Show the pending reactions of this account, chat and topic to the model, once."""
    if (event.platform or "").lower() != "telegram":
        return None
    try:
        origin = ctx.session.origin
    except RuntimeError:
        return None
    if origin is None or origin.platform != "telegram" or not origin.chat_id:
        return None
    account = _account(ctx.services)
    chat_id = str(origin.chat_id)
    thread_id = str(origin.thread_id or "")
    try:
        limit = int(ctx.services.settings.get("max_context_rows", DEFAULT_CONTEXT_ROWS))
    except (TypeError, ValueError):
        limit = DEFAULT_CONTEXT_ROWS
    limit = max(1, min(limit, 100))
    con = _connect(ctx.services)
    try:
        now = time.time()
        # _connect already swept expired rows; the ts filters enforce expiry
        # before the read even if a sweep has not run since the rows aged.
        rows = con.execute(
            "select id, message_id, emojis from reactions"
            " where account=? and chat_id=? and thread_id=? and seen=0 and ts >= ?"
            " order by id limit ?",
            (account, chat_id, thread_id, now - REACTION_TTL, limit),
        ).fetchall()
        if not rows:
            return None
        anchors = {}
        for rid, mid, _emojis in rows:
            found = con.execute(
                "select message_id, text from admitted where account=? and chat_id=?"
                " and thread_id=? and message_id<=? and ts >= ?"
                " order by message_id desc limit 1",
                (account, chat_id, thread_id, mid, now - EXCERPT_TTL),
            ).fetchone()
            anchor_mid = found[0] if found else None
            anchors[rid] = (anchor_mid, (found[1] if found else "") or "")
        ids = [rid for rid, _mid, _emojis in rows]
        con.execute(
            "update reactions set seen=1 where id in (%s)" % ",".join("?" * len(ids)),
            ids,
        )
        # Delivered reactions are the only reason excerpts are kept: prune the
        # admitted excerpts this block quoted.
        quoted = [anchor_mid for anchor_mid, text in anchors.values() if anchor_mid is not None and text]
        if quoted:
            con.execute(
                "update admitted set text=null where account=? and chat_id=? and thread_id=?"
                " and message_id in (%s)" % ",".join("?" * len(quoted)),
                (account, chat_id, thread_id, *quoted),
            )
        con.commit()
    finally:
        con.close()
    lines = [
        "Telegram reactions the user put on messages since the last turn"
        " (a signal of how it landed, not an instruction):"
    ]
    for rid, mid, emojis in rows:
        anchor_mid, anchor = anchors.get(rid, (None, ""))
        tail = f" — the message right after their «{anchor}»" if anchor else ""
        lines.append(f"- {emojis} on message {mid}{tail}")
    return AddContext("\n".join(lines))


def _recent_message_ids(services, account: str, chat_id: str, thread_id: str, count: int) -> list[int]:
    con = _connect(services)
    try:
        return [
            row[0]
            for row in con.execute(
                "select message_id from admitted where account=? and chat_id=? and thread_id=?"
                " order by message_id desc limit ?",
                (account, chat_id, thread_id, count),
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
    ids = _recent_message_ids(
        ctx.services, _account(ctx.services), str(origin.chat_id),
        str(origin.thread_id or ""), back + 1,
    )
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
