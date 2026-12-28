"""Hermes journal — a daily recap of what the agent actually did.

`journal_recap` reads the serving profile's stored sessions for one local day
(read-only, through `services.sessions`) and writes one small Markdown note:
`<journal dir>/YYYY-MM-DD.md` (default folder: the plugin's data dir / journal).

The session list is read page by page (newest activity first) until the requested
day is covered, so a day older than the newest page is still found.

Existing notes are preserved: this tool writes its recap inside
`<!-- hermes-journal:start -->` / `<!-- hermes-journal:end -->` markers, refreshes
only that block on later runs, leaves anything written outside it alone, never
touches a file without the markers, and never replaces a note that has content
with an empty recap.

No network, no credentials, no timers: it only reads session listings and writes
the one note.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from hermes_sdk import Plugin, ToolCall, ToolError

plugin = Plugin()

PAGE_SIZE = 100
START = "<!-- hermes-journal:start -->"
END = "<!-- hermes-journal:end -->"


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


def _block(day: dt.date, sessions) -> str:
    """The recap wrapped in the markers that let a later run refresh only this part."""
    return f"{START}\n{_render(day, sessions)}{END}\n"


def _listed_ts(session, *names):
    for name in names:
        value = getattr(session, name, None)
        if value:
            return float(value)
    return 0.0


def _sessions_for_day(sessions, start: float, end: float) -> list:
    """All sessions overlapping [start, end), paging until the day is covered.

    The session list is ordered by last activity, newest first, so once a page
    ends before `start` nothing later can touch the requested day.
    """
    rows = []
    offset = 0
    while True:
        page = list(sessions.list(limit=PAGE_SIZE, offset=offset, include_preview=True))
        if not page:
            break
        for s in page:
            first = _listed_ts(s, "started_at", "last_active")
            last = _listed_ts(s, "last_active", "started_at")
            if first < end and last >= start:
                rows.append(s)
        oldest = min(_listed_ts(s, "last_active", "started_at") for s in page)
        if len(page) < PAGE_SIZE or oldest < start:
            break
        offset += len(page)
    rows.sort(key=lambda s: _listed_ts(s, "started_at", "last_active"))
    return rows


def _existing_note(out_path: Path):
    """The note on disk, or None; a read error is a ToolError for the caller."""
    if not out_path.exists():
        return None, None
    try:
        return out_path.read_text(encoding="utf-8"), None
    except OSError as exc:
        return None, ToolError(f"could not read {out_path}: {exc}")


def _merge(existing: str, block: str):
    """Replace the marked block in an existing note, keeping text outside it.

    Returns None when the note has no usable marker pair (it is left untouched).
    """
    start_at = existing.find(START)
    if start_at == -1:
        return None
    end_at = existing.find(END, start_at)
    if end_at == -1:
        return None
    tail = existing[end_at + len(END):]
    if tail.startswith("\n"):
        tail = tail[1:]
    return existing[:start_at] + block + tail


@plugin.tool(toolset="hermes-journal", emoji="📔")
def journal_recap(ctx: ToolCall, date: str = "", write: bool = True, directory: str = "") -> dict:
    """Write a recap of one day's Hermes sessions to a Markdown note.

    date: YYYY-MM-DD (default: today, local time). write=False returns the
    markdown without writing a file. directory overrides the journal folder.
    An existing note is preserved: only the recap between the plugin's markers
    is refreshed; a note without them is left untouched, and an empty recap
    never replaces a note that has content.
    """
    try:
        day = dt.date.fromisoformat(date) if date else dt.date.today()
    except ValueError:
        return ToolError("date must be YYYY-MM-DD")
    start, end = _day_window(day)
    try:
        rows = _sessions_for_day(ctx.services.sessions, start, end)
    except Exception as exc:  # SessionStoreError
        return ToolError(f"could not read sessions: {exc}")
    body = _render(day, rows)
    if not write:
        return {"date": day.isoformat(), "sessions": len(rows), "markdown": body}
    folder = (directory or str(ctx.services.settings.get("directory", "") or "")).strip()
    out_dir = Path(folder).expanduser() if folder else Path(ctx.services.data_dir) / "journal"
    out_path = out_dir / f"{day.isoformat()}.md"
    denied = ctx.services.policy.check_write(str(out_path))
    if denied:
        return ToolError(f"write refused: {denied}")
    existing, error = _existing_note(out_path)
    if error is not None:
        return error
    block = _block(day, rows)
    if existing is not None:
        merged = _merge(existing, block)
        if merged is None:
            # a daily note this tool did not write: preserve it as it is
            return {"date": day.isoformat(), "sessions": len(rows), "path": str(out_path),
                    "markdown": existing, "preserved": True}
        if not rows and existing.strip():
            # never replace a note that has content with an empty recap
            return {"date": day.isoformat(), "sessions": 0, "path": str(out_path),
                    "markdown": existing, "preserved": True}
        content = merged
    else:
        content = block
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
    except OSError as exc:
        return ToolError(f"could not write {out_path}: {exc}")
    return {"date": day.isoformat(), "sessions": len(rows), "path": str(out_path), "markdown": body}
