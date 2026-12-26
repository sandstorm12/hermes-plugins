"""live-status-bubble — a temporary Telegram bubble edited in place while a turn runs.

On each Telegram turn the plugin sends one message (a spinner and the current
tool name) and edits it about twice a second. The bubble is deleted as soon as
the reply starts streaming in text, when the turn ends or is interrupted, or when
the session closes. A bubble older than MAX_LIFETIME is deleted on its own in
case a stop signal was missed.
"""
from __future__ import annotations

import threading
import time

from hermes_sdk import HookContext, Plugin, session, stream, tool, turn

plugin = Plugin()

SPIN = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
INTERVAL = 0.5
MAX_LIFETIME = 900.0

_lock = threading.Lock()
_bubbles: dict[str, dict] = {}


def _api(services, method: str, **params):
    token = services.secrets.get("TELEGRAM_BOT_TOKEN")
    if not token:
        return None
    try:
        resp = services.http.request(
            "POST", f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=15
        )
        return resp.json()
    except Exception:
        return None


def _stop(session_id=None, session_key=None, platform=None) -> None:
    with _lock:
        if session_id is not None:
            state = _bubbles.pop(session_id, None)
            if state:
                state["stop"] = True
        if session_key is not None:
            matched = [
                sid for sid, st in _bubbles.items() if st.get("key") == session_key
            ]
            if not matched and platform == "telegram":
                matched = [sid for sid, st in _bubbles.items() if not st.get("key")]
            for sid in matched:
                _bubbles.pop(sid)["stop"] = True


def _loop(services, state: dict) -> None:
    i = 0
    deadline = time.monotonic() + MAX_LIFETIME
    while not state.get("stop") and time.monotonic() < deadline:
        text = f"{SPIN[i % len(SPIN)]} {state.get('status') or 'thinking…'}"
        data = _api(
            services,
            "editMessageText",
            chat_id=state["chat"],
            message_id=state["mid"],
            text=text,
        )
        if isinstance(data, dict) and data.get("ok") is False:
            if "not found" in str(data.get("description") or "").lower():
                return
        i += 1
        time.sleep(INTERVAL)
    _api(services, "deleteMessage", chat_id=state["chat"], message_id=state["mid"])


@plugin.on(turn.before_start)
def start_bubble(ctx: HookContext, event) -> None:
    if (event.platform or "").lower() != "telegram" or not event.session_id:
        return None
    origin = ctx.session.origin
    if origin is None or origin.platform != "telegram" or not origin.chat_id:
        return None
    chat = str(origin.chat_id)
    params = {"chat_id": chat, "text": "⠋ thinking…"}
    if origin.thread_id:
        try:
            params["message_thread_id"] = int(origin.thread_id)
        except (TypeError, ValueError):
            pass
    with _lock:
        previous = _bubbles.pop(event.session_id, None)
        if previous:
            previous["stop"] = True
        data = _api(ctx.services, "sendMessage", **params)
        try:
            mid = int(data["result"]["message_id"])
        except (TypeError, ValueError, KeyError):
            return None
        state = {
            "chat": chat,
            "mid": mid,
            "status": "thinking…",
            "stop": False,
            "key": ctx.session.key,
        }
        _bubbles[event.session_id] = state
    threading.Thread(
        target=_loop, args=(ctx.services, state), name="live-status-bubble", daemon=True
    ).start()
    return None


@plugin.on(tool.started)
def show_tool(ctx: HookContext, event) -> None:
    with _lock:
        state = _bubbles.get(event.session_id)
        if state and not state.get("stop"):
            state["status"] = f"{event.tool_name}…"
    return None


@plugin.on(stream.delta)
def stop_on_text(ctx: HookContext, event) -> None:
    if getattr(event, "kind", "text") == "text":
        _stop(session_id=event.session_id)
    return None


@plugin.on(turn.end)
def stop_on_turn_end(ctx: HookContext, event) -> None:
    _stop(session_id=event.session_id)
    return None


@plugin.on(turn.interrupted)
def stop_on_interrupt(ctx: HookContext, event) -> None:
    _stop(session_key=event.session_key, platform=event.platform)
    return None


@plugin.on(session.close)
def stop_on_session_close(ctx: HookContext, event) -> None:
    _stop(session_id=event.session_id)
    return None
