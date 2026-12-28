"""kiln — long jobs in their own systemd user units, with live progress in the chat.

kiln_start launches a command under systemd-run --user (outside the Hermes
worker cgroup, so a gateway restart or the 4 GiB cap does not touch it) and
starts a small thread that every few minutes posts one line into the chat
where the job was started — elapsed, the last log line, GPU use — editing the
same message in place. When the job exits the line becomes the final verdict
(exit code / stopped), and the thread ends.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time

from hermes_sdk import Plugin, ToolCall, ToolError

from . import core

logger = logging.getLogger(__name__)

plugin = Plugin()

DEFAULT_EVERY = 180
MIN_EVERY = 10


@plugin.tool(
    toolset="kiln",
    emoji="🔥",
    summary="Run a long command in its own systemd unit with live chat progress",
)
def kiln_start(
    ctx: ToolCall,
    command: str,
    name: str = "",
    workdir: str = "",
    every: int = 0,
) -> dict:
    """Start `command` as a background systemd --user unit and report its progress into
    this chat. Use it for training runs, scrapes, renders, builds — work that takes
    minutes or hours — instead of a blocking terminal call or a background terminal
    job (which dies with the gateway and is capped at 4 GiB). The launch runs through
    Hermes's terminal tool, so the terminal command guards and approval prompt apply
    (the launch is a `bash -c` shell command, so Hermes's shell-flag rule asks for
    approval); the command itself then goes to `/bin/bash -c` unchanged in `workdir`
    (default: this conversation's directory); give an absolute interpreter path (e.g.
    a conda env python) since a login shell's PATH applies. `name` is the short handle
    used by the other tools (default: job-xxxx). stdout and stderr go to a new log
    file the plugin creates for the job in its own logs directory. `every` is the
    progress interval in seconds (default: the profile's `progress_every` setting,
    180). Returns the job record; one chat line is posted/edited every interval and a
    final line when the job exits.
    """
    try:
        services = ctx.services
        step = int(every or services.settings.get("progress_every", DEFAULT_EVERY))
        step = max(MIN_EVERY, step)
        cwd = ctx.session.cwd or ""
        rec = core.start(services, command, name=name, workdir=workdir,
                         every=step, cwd=cwd)
    except ValueError as exc:
        return ToolError(str(exc))
    _spawn_ticker(ctx, rec["name"], step)
    out = core.brief(rec)
    out["progress_every"] = step
    return out


@plugin.tool(toolset="kiln", emoji="🔥", summary="Status of a kiln job")
def kiln_status(ctx: ToolCall, name: str) -> dict:
    """Live state of a job started with kiln_start: `state` is "running" or "done",
    `exit_code` the command's exit code once done (137 = killed, e.g. out of memory),
    `running_for` the elapsed time, `last` the last line of its log. Re-checks systemd
    each call, so it is accurate even after a gateway restart."""
    try:
        rec = core.get(ctx.services, name)
        if rec is None:
            return ToolError(f"no job named {name!r}")
        rec = core.refresh(ctx.services, rec)
    except ValueError as exc:
        return ToolError(str(exc))
    out = core.brief(rec)
    end = rec.get("ended") or time.time()
    out["running_for"] = core.fmt_duration(end - (rec.get("started") or end))
    out["last"] = core.last_line(rec.get("log", ""))
    return out


@plugin.tool(toolset="kiln", emoji="🔥", summary="Tail a kiln job's log")
def kiln_log(ctx: ToolCall, name: str, lines: int = 40) -> dict:
    """The last `lines` lines of a kiln job's log file. Use it when the progress line
    is not enough (a traceback, a metric you want to read)."""
    rec = core.get(ctx.services, name)
    if rec is None:
        return ToolError(f"no job named {name!r}")
    return {
        "name": rec["name"],
        "log": rec.get("log"),
        "text": core.tail(rec.get("log", ""), lines),
    }


@plugin.tool(toolset="kiln", emoji="🔥", summary="Stop a running kiln job")
def kiln_stop(ctx: ToolCall, name: str) -> dict:
    """Stop a running kiln job (`systemctl --user stop` on its unit). The progress
    message turns into the stopped line on the next tick or right away."""
    try:
        rec = core.stop(ctx.services, name)
    except ValueError as exc:
        return ToolError(str(exc))
    return {"name": rec["name"], "unit": rec["unit"], "state": rec["state"],
            "stopped": True}


@plugin.tool(toolset="kiln", emoji="🔥", summary="List kiln jobs")
def kiln_list(ctx: ToolCall, include_done: bool = False) -> dict:
    """Jobs started with kiln_start — running ones only by default; pass
    include_done=true to also list finished ones (newest last)."""
    rows = []
    now = time.time()
    for rec in core.list_jobs(ctx.services, include_done):
        out = core.brief(rec)
        end = rec.get("ended") or now
        out["running_for"] = core.fmt_duration(end - (rec.get("started") or end))
        rows.append(out)
    return {"jobs": rows}


def _spawn_ticker(ctx: ToolCall, name: str, every: int) -> None:
    try:
        services = ctx.services
        session = ctx.session
        ccopy = contextvars.copy_context()
    except RuntimeError:
        return
    box = {"handle": None, "dead": False}
    threading.Thread(
        target=_tick_loop,
        args=(services, name, session, ccopy, every, box),
        name="kiln-ticker",
        daemon=True,
    ).start()


def _tick_loop(services, name, session, ccopy, every, box) -> None:
    while True:
        time.sleep(every)
        try:
            rec = core.get(services, name)
            if rec is None:
                return
            rec = core.refresh(services, rec)
            if rec.get("state") == "done":
                _send(session, ccopy, box,
                      core.final_text(rec, rec.get("exit_code")))
                return
            _send(session, ccopy, box, core.progress_text(rec))
        except Exception:
            logger.warning("kiln: tick for %s failed", name, exc_info=True)


def _send(session, ccopy, box, text: str) -> bool:
    if box["dead"]:
        return False
    try:
        if box["handle"] is None:
            posted = ccopy.run(lambda: session.post(text))
            if getattr(posted, "ok", False):
                box["handle"] = posted
                return True
            logger.info("kiln: chat post refused: %s",
                        getattr(posted, "error", ""))
            box["dead"] = True
            return False
        posted = ccopy.run(lambda: box["handle"].edit(text))
        if getattr(posted, "ok", False):
            box["handle"] = posted
            return True
        posted = ccopy.run(lambda: session.post(text))
        if getattr(posted, "ok", False):
            box["handle"] = posted
            return True
        logger.info("kiln: chat update refused: %s",
                    getattr(posted, "error", ""))
        box["dead"] = True
        return False
    except Exception:
        logger.warning("kiln: chat update failed", exc_info=True)
        box["dead"] = True
        return False


@plugin.setup
def _setup(ctx) -> None:
    core.load(ctx.services)


plugin.skill("kiln", "skills/kiln/SKILL.md", "How to run long jobs with kiln")
