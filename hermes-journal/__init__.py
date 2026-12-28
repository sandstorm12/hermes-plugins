"""Hermes journal — a daily recap of what the agent actually did.

`journal_recap` reads the serving profile's stored sessions for one local day
(read-only, through `services.sessions`) and writes one small Markdown note:
`<journal dir>/YYYY-MM-DD.md` (default folder: the plugin's data dir / journal).

No network, no credentials, no timers: it only reads session listings and writes
the one note.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from hermes_sdk import Plugin, ToolCall, ToolError

plugin = Plugin()

DEFAULT_MAX_SESSIONS = 100


def _day_window(day: dt.date) -> tuple[float, float]:
    """Epoch seconds [start, end) of a local calendar day."""
    local = dt.datetime.now().astimezone().tzinfo
    start = dt.datetime(day.year, day.month, day.day, tzinfo=local)
    return start.timestamp(), (start + dt.timedelta(days=1)).timestamp()


def _hhmm(ts: float, tz) -> str:
    return dt.datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def _label(session) -> str:
    title = (getattr(session, "title", None) or "").strip()
    preview = (getattr(session, "preview", None) or "").strip().replace("\n", " ")
    if title:
        return title
    if preview:
        return preview[:80] + ("…" if len(preview) > 80 else "")
    return "(untitled)"


def _render(day: dt.date, sessions) -> str:
    tz = dt.datetime.now().astimezone().tzinfo
    lines = [f"# Hermes journal — {day.isoformat()}", ""]
    if not sessions:
        lines.append("No Hermes sessions were active that day.")
        return "\n".join(lines) + "\n"
    msgs = sum(int(getattr(s, "message_count", 0) or 0) for s in sessions)
    calls = sum(int(getattr(s, "tool_call_count", 0) or 0) for s in sessions)
    lines.append(f"{len(sessions)} session(s), {msgs} messages, {calls} tool calls.")
    lines.append("")
    for s in sessions:
        start = getattr(s, "started_at", None) or getattr(s, "last_active", None)
        end = getattr(s, "last_active", None) or start
        span = f"{_hhmm(start, tz)}–{_hhmm(end, tz)}" if start else "??:??"
        bits = [f"- **{span}** · {_label(s)}"]
        src = getattr(s, "source", "") or ""
        if src:
            bits.append(f"· {src}")
        bits.append(f"· {int(getattr(s, 'message_count', 0) or 0)} msg, "
                    f"{int(getattr(s, 'tool_call_count', 0) or 0)} tool calls")
        lines.append(" ".join(bits))
    return "\n".join(lines) + "\n"


@plugin.tool(toolset="hermes-journal", emoji="📔")
def journal_recap(ctx: ToolCall, date: str = "", write: bool = True, directory: str = "") -> dict:
    """Write a recap of one day's Hermes sessions to a Markdown note.

    date: YYYY-MM-DD (default: today, local time). write=False returns the
    markdown without writing a file. directory overrides the journal folder.
    """
    try:
        day = dt.date.fromisoformat(date) if date else dt.date.today()
    except ValueError:
        return ToolError("date must be YYYY-MM-DD")
    start, end = _day_window(day)
    try:
        listed = ctx.services.sessions.list(limit=DEFAULT_MAX_SESSIONS, include_preview=True)
    except Exception as exc:  # SessionStoreError
        return ToolError(f"could not read sessions: {exc}")
    rows = [s for s in listed
            if (getattr(s, "started_at", None) or getattr(s, "last_active", None) or 0) < end
            and (getattr(s, "last_active", None) or getattr(s, "started_at", None) or 0) >= start]
    rows.sort(key=lambda s: getattr(s, "started_at", None) or getattr(s, "last_active", None) or 0)
    markdown = _render(day, rows)
    if not write:
        return {"date": day.isoformat(), "sessions": len(rows), "markdown": markdown}
    folder = (directory or str(ctx.services.settings.get("directory", "") or "")).strip()
    out_dir = Path(folder).expanduser() if folder else Path(ctx.services.data_dir) / "journal"
    out_path = out_dir / f"{day.isoformat()}.md"
    denied = ctx.services.policy.check_write(str(out_path))
    if denied:
        return ToolError(f"write refused: {denied}")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_text(markdown, encoding="utf-8")
    except OSError as exc:
        return ToolError(f"could not write {out_path}: {exc}")
    return {"date": day.isoformat(), "sessions": len(rows), "path": str(out_path), "markdown": markdown}
