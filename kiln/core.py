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


def _load(services) -> dict:
    try:
        with open(_jobs_file(services), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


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


def unit_state(unit: str) -> str:
    try:
        res = _run([SYSTEMCTL, "--user", "show", unit,
                    "--property=ActiveState", "--value"], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def is_active(unit: str) -> bool:
    return unit_state(unit) in _ACTIVE


def unit_exit(unit: str) -> int | None:
    try:
        res = _run([SYSTEMCTL, "--user", "show", unit,
                    "--property=ExecMainStatus,Result"], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    vals = {}
    for line in (res.stdout or "").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            vals[key.strip()] = value.strip()
    if "ExecMainStatus" not in vals:
        return None
    try:
        code = int(vals["ExecMainStatus"] or 0)
    except ValueError:
        return None
    result = vals.get("Result") or ""
    if result == "signal":
        return 128 + code
    if result in ("success", "exit-code"):
        return code
    return None


def read_rc(rec: dict) -> int | None:
    try:
        text = Path(rec.get("rc") or "").read_text().strip()
    except OSError:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def start(services, command: str, name: str = "", workdir: str = "",
          log: str = "", every: int = 180, cwd: str = "") -> dict:
    err = check_systemd()
    if err:
        raise ValueError(err)
    command = (command or "").strip()
    if not command:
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
    unit = _new_unit(name)
    d = _dir(services)
    logp = Path(log).expanduser() if log else d / "logs" / f"{unit}.log"
    logp.parent.mkdir(parents=True, exist_ok=True)
    rcp = d / "logs" / f"{unit}.rc"
    script = command + f"\nprintf '%s' \"$?\" > {shlex.quote(str(rcp))}\n"
    argv = [
        SYSTEMD_RUN, "--user", f"--unit={unit}",
        f"--description=kiln: {name}"[:200],
        f"--property=StandardOutput=append:{logp}",
        f"--property=StandardError=append:{logp}",
        f"--property=WorkingDirectory={wd}",
        "--", "/bin/bash", "-c", script,
    ]
    res = _run(argv)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:300]
        raise ValueError(f"systemd-run failed: {detail}")
    rec = {
        "name": name,
        "unit": unit,
        "command": command,
        "log": str(logp),
        "rc": str(rcp),
        "workdir": str(wd),
        "started": time.time(),
        "every": int(every),
        "state": "running",
        "exit_code": None,
        "ended": None,
        "stopped": False,
    }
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
    if rec.get("state") == "done":
        return rec
    unit = rec.get("unit", "")
    rc = read_rc(rec)
    active = is_active(unit)
    if rc is None and not active and time.time() - rec.get("started", 0) < 5:
        return rec
    if rc is None and active:
        return rec
    if rc is None:
        rc = unit_exit(unit)
    rec["exit_code"] = rc
    rec["ended"] = time.time()
    rec["state"] = "done"
    jobs = load(services)
    jobs[rec["name"]] = rec
    with _LOCK:
        _save(services, jobs)
    try:
        _run([SYSTEMCTL, "--user", "reset-failed", unit], timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    return rec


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
