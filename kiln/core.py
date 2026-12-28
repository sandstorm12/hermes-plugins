"""kiln job records and systemd calls: start, refresh, tail, progress text."""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

SYSTEMD_RUN = "systemd-run"
SYSTEMCTL = "systemctl"

_ACTIVE = ("active", "activating", "deactivating", "reloading")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()


def _run(argv, timeout=30):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def check_systemd() -> str | None:
    if os.name != "posix" or not shutil.which(SYSTEMD_RUN) \
            or not shutil.which(SYSTEMCTL):
        return ("kiln needs Linux with a systemd --user session "
                "(systemd-run and systemctl on PATH)")
    try:
        res = _run([SYSTEMCTL, "--user", "show-environment"], timeout=10)
    except OSError as exc:
        return f"systemd --user is not reachable: {exc}"
    if res.returncode != 0:
        detail = (res.stderr or "").strip()[:200]
        return f"systemd --user is not reachable: {detail}"
    return None


def _dir(services) -> Path:
    d = Path(services.data_dir)
    (d / "logs").mkdir(parents=True, exist_ok=True)
    return d


def _jobs_file(services) -> Path:
    return _dir(services) / "jobs.json"


def _job_log_file(services, rec: dict) -> str:
    """*rec*'s log path when it is the file this plugin created for that job, else "".

    Only ``logs/<unit>.log`` under the plugin's own data directory counts: a record
    that points anywhere else (an older job started with a custom path, or a
    hand-edited jobs.json) gives no path to read.
    """
    path = rec.get("log")
    unit = rec.get("unit") or ""
    if not path or not unit:
        return ""
    try:
        logs = (Path(services.data_dir) / "logs").resolve()
        p = Path(path).resolve()
    except OSError:
        return ""
    if p.parent != logs or p.name != f"{unit}.log":
        return ""
    return str(p)


def _load(services) -> dict:
    try:
        with open(_jobs_file(services), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for rec in data.values():
        if isinstance(rec, dict) and rec.get("log") and not _job_log_file(services, rec):
            rec["log"] = ""
    return data


def load(services) -> dict:
    with _LOCK:
        return _load(services)


def _save(services, jobs) -> None:
    path = _jobs_file(services)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(jobs, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.").lower()
    return (s or "job")[:32]


def _new_unit(name: str) -> str:
    return f"kiln-{_slug(name)}-{secrets.token_hex(2)}"


def _one_line(text: str, limit: int = 120) -> str:
    return " ".join((text or "").split())[:limit]


def _sd_path(path) -> str:
    """A path for a systemd unit property: ``%`` starts a specifier there."""
    return str(path).replace("%", "%%")


def launch_command(unit: str, name: str, logp: Path, wd: Path, command: str) -> str:
    """The terminal command that starts the job's unit.

    ``systemd-run`` receives *command* as one argv element for ``/bin/bash -c``, so
    the text reaches bash unchanged; ``shlex.quote`` keeps every argv element exact
    through the shell that runs this line.
    """
    argv = [
        SYSTEMD_RUN, "--user", f"--unit={unit}", "--remain-after-exit",
        f"--description=kiln: {_one_line(name)}",
        f"--property=StandardOutput=append:{_sd_path(logp)}",
        f"--property=StandardError=append:{_sd_path(logp)}",
        f"--property=WorkingDirectory={_sd_path(wd)}",
        "--", "/bin/bash", "-c", command,
    ]
    return " ".join(shlex.quote(arg) for arg in argv)


def _terminal(services, text: str) -> dict:
    """Run *text* through Hermes's terminal tool and return its result envelope.

    The terminal tool is Hermes's own command path: pre-tool policy hooks, the
    hardline floor, user deny rules, the allowlist, dangerous-pattern detection,
    smart approval and the human approval prompt all run before the command does,
    and the configured terminal backend runs it.
    """
    try:
        result = services.tools.call("terminal", {"command": text, "timeout": 120})
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            "kiln: Hermes's terminal tool is not available in this call "
            f"({exc}); kiln_start launches jobs through it") from None
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return {"output": result, "exit_code": None}
    if not isinstance(result, dict):
        raise ValueError("kiln: Hermes's terminal tool returned no result")
    return result


def start_launch(services, unit: str, name: str, logp: Path, wd: Path,
                 command: str) -> None:
    """Ask Hermes's terminal tool to start the unit; raise ValueError on refusal."""
    launch = launch_command(unit, name, logp, wd, command)
    # The outer bash -c is the model command's shell-command payload to the guard:
    # Hermes's command policy reads it (and the systemd-run line that runs it) before
    # anything starts, and prompts for approval like any flagged terminal command.
    result = _terminal(services, "bash -c " + shlex.quote(launch))
    status = str(result.get("status") or "")
    if status in ("blocked", "pending_approval", "approval_required", "error"):
        message = result.get("message") or result.get("error") or "the terminal tool refused the launch"
        raise ValueError(str(message))
    code = result.get("exit_code")
    if code != 0:
        detail = str(result.get("error") or result.get("output") or "").strip()[:300]
        if "not available to this call" in detail:
            raise ValueError(
                "kiln: the terminal tool is not available in this call; "
                "kiln_start launches jobs through it")
        raise ValueError(f"systemd-run failed: {detail or 'no output'}")


def unit_facts(unit: str) -> dict:
    """The systemd facts about *unit* kiln reads, in one ``systemctl show`` call."""
    try:
        res = _run([SYSTEMCTL, "--user", "show", unit,
                    "--property=LoadState,ActiveState,SubState,ExecMainStatus,Result"],
                   timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    vals = {}
    for line in (res.stdout or "").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            vals[key.strip()] = value.strip()
    return vals


def outcome(unit: str) -> tuple[bool, int | None]:
    """``(still running, exit code)`` for *unit* from one query.

    kiln starts the unit with ``--remain-after-exit`` so systemd keeps it after the
    command ends: a clean exit is ActiveState=active / SubState=exited with
    ExecMainStatus 0, a failure is ActiveState=failed. Without it a successful
    transient unit is unloaded at once and its exit cannot be read.
    """
    vals = unit_facts(unit)
    state = vals.get("ActiveState") or ""
    substate = vals.get("SubState") or ""
    if state in _ACTIVE and substate not in ("exited", "dead"):
        return True, None
    if vals.get("LoadState") in ("not-found", "") or "ExecMainStatus" not in vals:
        return False, None
    try:
        code = int(vals["ExecMainStatus"] or 0)
    except ValueError:
        return False, None
    result = vals.get("Result") or ""
    if result == "signal":
        return False, 128 + code
    if result in ("success", "exit-code"):
        return False, code
    return False, None


def is_active(unit: str) -> bool:
    return outcome(unit)[0]


def read_rc(rec: dict) -> int | None:
    """Exit code from the rc file older kiln versions wrote beside the log."""
    rc = rec.get("rc")
    if not rc:
        return None
    try:
        text = Path(rc).read_text().strip()
    except OSError:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def start(services, command: str, name: str = "", workdir: str = "",
          every: int = 180, cwd: str = "") -> dict:
    err = check_systemd()
    if err:
        raise ValueError(err)
    if not (command or "").strip():
        raise ValueError("empty command")
    name = (name or "").strip() or f"job-{secrets.token_hex(2)}"
    jobs = load(services)
    old = jobs.get(name)
    if old and old.get("state") == "running" and is_active(old.get("unit", "")):
        raise ValueError(
            f"job {name!r} is still running (unit {old.get('unit')})")
    wd = Path(workdir or cwd or Path.home()).expanduser()
    if not wd.is_dir():
        raise ValueError(f"workdir is not a directory: {wd}")
    d = _dir(services)
    rec = None
    last_err = ""
    for _ in range(5):
        unit = _new_unit(name)
        logp = d / "logs" / f"{unit}.log"
        try:
            # A file created for this job alone; never appended to an existing one.
            fd = os.open(logp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        try:
            start_launch(services, unit, name, logp, wd, command)
            rec = {
                "name": name,
                "unit": unit,
                "command": command,
                "log": str(logp),
                "workdir": str(wd),
                "started": time.time(),
                "every": int(every),
                "state": "running",
                "exit_code": None,
                "ended": None,
                "stopped": False,
            }
            break
        except ValueError as exc:
            last_err = str(exc)
            try:
                logp.unlink()
            except OSError:
                pass
            if "already exists" not in last_err:
                break
    if rec is None:
        raise ValueError(last_err or "systemd-run failed")
    jobs[name] = rec
    with _LOCK:
        _save(services, jobs)
    return rec


def get(services, name: str) -> dict | None:
    key = (name or "").strip()
    if not key:
        return None
    jobs = load(services)
    if key in jobs:
        return jobs[key]
    for rec in jobs.values():
        if rec.get("unit") == key:
            return rec
    return None


def refresh(services, rec: dict) -> dict:
    """Bring *rec* up to date; concurrent callers (ticker + kiln_status) serialize.

    One caller reads the unit's exit status once and saves the done record; a
    second caller re-reads the store under the lock and sees it done, so it never
    reads the unloaded unit (whose ``systemctl show`` defaults would say exit 0).
    """
    with _REFRESH_LOCK:
        return _refresh(services, rec)


def _refresh(services, rec: dict) -> dict:
    jobs = load(services)
    cur = jobs.get(rec.get("name") or "")
    if not isinstance(cur, dict):
        cur = rec
    if cur.get("state") == "done":
        return cur
    unit = cur.get("unit", "")
    rc = read_rc(cur)
    active, code = outcome(unit)
    if rc is None and code is None:
        if active or time.time() - cur.get("started", 0) < 5:
            return cur
    if rc is None:
        rc = code
    cur["exit_code"] = rc
    cur["ended"] = time.time()
    cur["state"] = "done"
    jobs[cur["name"]] = cur
    with _LOCK:
        _save(services, jobs)
    for action in ("stop", "reset-failed"):
        try:
            _run([SYSTEMCTL, "--user", action, unit], timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    return cur


def stop(services, name: str) -> dict:
    rec = get(services, name)
    if rec is None:
        raise ValueError(f"no job named {name!r}")
    if rec.get("state") == "running":
        try:
            res = _run([SYSTEMCTL, "--user", "stop", rec["unit"]],
                       timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"stop failed: {exc}")
        if res.returncode != 0:
            detail = (res.stderr or "").strip()[:200]
            raise ValueError(f"stop failed: {detail}")
        rec["stopped"] = True
        rec["state"] = "done"
        rec["ended"] = time.time()
        rec["exit_code"] = None
        jobs = load(services)
        jobs[rec["name"]] = rec
        with _LOCK:
            _save(services, jobs)
    return rec


def list_jobs(services, include_done: bool = False) -> list[dict]:
    out = []
    for rec in load(services).values():
        rec = refresh(services, rec)
        if rec.get("state") == "done" and not include_done:
            continue
        out.append(rec)
    out.sort(key=lambda r: r.get("started") or 0)
    return out


def _iso(ts) -> str | None:
    if not ts:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def brief(rec: dict) -> dict:
    return {
        "name": rec["name"],
        "unit": rec["unit"],
        "state": rec["state"],
        "exit_code": rec.get("exit_code"),
        "stopped": bool(rec.get("stopped")),
        "started": _iso(rec.get("started")),
        "ended": _iso(rec.get("ended")),
        "log": rec.get("log"),
        "workdir": rec.get("workdir"),
        "command": rec.get("command"),
    }


def fmt_duration(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m}m"
    return f"{m // 60}h {m % 60:02d}m"


def _tail_bytes(path: str, limit: int = 16384) -> bytes:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read()
    except OSError:
        return b""


def last_line(path: str, limit: int = 16384) -> str:
    text = _tail_bytes(path, limit).decode("utf-8", "replace")
    parts = [p.strip() for p in re.split(r"[\r\n]+", text) if p.strip()]
    if not parts:
        return ""
    line = _ANSI.sub("", parts[-1])
    line = re.sub(r"\s+", " ", line).strip()
    return line[:120]


def tail(path: str, lines: int = 40) -> str:
    text = _ANSI.sub("", _tail_bytes(path, 65536).decode("utf-8", "replace"))
    rows = text.splitlines()
    return "\n".join(rows[-max(1, int(lines)):])


def gpu_text() -> str:
    if not shutil.which("nvidia-smi"):
        return ""
    try:
        res = _run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,"
                    "memory.total", "--format=csv,noheader,nounits"],
                   timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    if res.returncode != 0:
        return ""
    rows = []
    for line in (res.stdout or "").splitlines()[:2]:
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 3:
            continue
        try:
            util = int(float(cols[0]))
            used = float(cols[1])
            total = float(cols[2])
        except ValueError:
            continue
        rows.append(f"GPU {util}% · {used / 1024:.1f}/{total / 1024:.0f} GB")
    return " | ".join(rows)


def progress_text(rec: dict) -> str:
    now = time.strftime("%H:%M")
    elapsed = fmt_duration(time.time() - (rec.get("started") or time.time()))
    parts = [f"⏳ {now} — {rec['name']}", elapsed]
    line = last_line(rec.get("log", ""))
    if line:
        parts.append(line)
    gpu = gpu_text()
    if gpu:
        parts.append(gpu)
    return " · ".join(parts)


def final_text(rec: dict, code) -> str:
    end = rec.get("ended") or time.time()
    dur = fmt_duration(end - (rec.get("started") or end))
    if rec.get("stopped"):
        return f"■ {rec['name']} — stopped · {dur}"
    mark = "✓" if code == 0 else "✗"
    what = f"exit {code}" if code is not None else "ended"
    text = f"{mark} {rec['name']} — {what} · {dur}"
    if code not in (0, None):
        line = last_line(rec.get("log", ""))
        if line:
            text += f" · {line}"
    return text
