# kiln

Long-running commands in their own systemd --user units, with one live
progress line edited in place in the chat.

The name is the picture: you fire something in the kiln and watch it through
the peephole.

- `kiln_start` launches the command with `systemd-run --user --unit=kiln-<name>-xxxx`:
  its own cgroup (outside Hermes's 4 GiB worker scope), surviving a gateway
  restart. stdout and stderr are appended to one log file.
- Every `progress_every` seconds (180 by default) the plugin posts one line
  into the chat where the job was started and edits it in place:

      ⏳ 22:40 — actor · 12m · 8/20 [40%] · GPU 44% · 11.8/24 GB

  The time is the clock, then the job name, elapsed time, the last non-empty
  line of the log (tqdm bars read well), and GPU use when `nvidia-smi` is
  present.
- When the job exits the line becomes `✓ actor — exit 0 · 1h 12m`, or
  `✗ actor — exit 137 · 3m · <last log line>`; after `kiln_stop` it is
  `■ actor — stopped · 2m`.
- The command runs under `/bin/bash -c` in `workdir` (default: the
  conversation's directory). Name an absolute interpreter path (e.g. a conda
  env's python) — a login shell's PATH applies, no env is activated for you.

## Tools

| Tool | What it does |
|---|---|
| `kiln_start(command, name="", workdir="", log="", every=0)` | Start a job; returns its record at once. `name` is the handle (default `job-xxxx`), `every` overrides the progress interval for this job. |
| `kiln_status(name)` | State (`running` / `done`), exit code, elapsed, last log line. Re-checks systemd, so it is right after a gateway restart too. |
| `kiln_log(name, lines=40)` | Tail of the log file. |
| `kiln_stop(name)` | `systemctl --user stop` the unit. |
| `kiln_list(include_done=false)` | Running jobs; finished ones too when asked. |

A bundled skill (`kiln:kiln`) tells the agent when and how to use them.

## Requirements

- Linux with a systemd --user session (`systemd-run`, `systemctl`).
- Hermes 1.1.0+ (Python SDK).
- `nvidia-smi` is optional — without it the GPU part is left out.

## Settings

- `progress_every` (int, default 180): seconds between progress lines
  (10–3600). Per-job override with `every=`.

## Limits

- A gateway restart or plugin reload stops the chat line (its thread lived in
  the gateway process). The unit keeps running; `kiln_status`, `kiln_log` and
  `kiln_stop` still work. Starting a new job gives you a line again.
- Progress is posted through the Hermes session API into the conversation
  that started the job when that conversation is served by the gateway
  (Telegram, Discord, ...). A standalone CLI session or a cron run has no
  chat route: the post is refused and skipped silently; the tools still work.
- `kiln_start` runs the command as your user directly — it does not pass
  through the terminal tool's approval prompt. Ask before using it if the
  command is destructive.
- Exit codes come from a small `printf "$?"` wrapper appended to the command
  (and from `systemctl show` when the wrapper did not run, e.g. the unit was
  killed).

## Disclosure

- Runs `systemd-run --user` and `systemctl --user show|stop|reset-failed` for
  the plugin's own `kiln-*` units, and `nvidia-smi` when installed.
- Executes the command the model passes, under `/bin/bash -c`, as the user
  running Hermes.
- Writes `jobs.json`, `logs/<unit>.log` and `logs/<unit>.rc` in the plugin's
  data directory (or the `log` path passed), and reads the log files it
  writes.
- One daemon thread per running job, waking every `progress_every` seconds and
  ending with the final line; posts through the Hermes SDK session API
  (`session.post` / `PostedMessage.edit`), no network calls of its own, no
  credentials, no environment variables, no telemetry, no self-update.

## Install

From the plugin catalog (once listed):

    hermes plugins install kiln --enable --yes-deps

Or straight from this repository:

    hermes plugins install sandstorm12/hermes-plugins#kiln --enable

New sessions get the `kiln` toolset; hooks/threads reload in the running
gateway when the plugin is enabled.

## Files

- `plugin.yaml` — manifest (capability lists generated with
  `hermes plugins manifest .`)
- `__init__.py` — tools, the ticker thread, chat posting
- `core.py` — systemd calls, job records, log tail, progress/final lines
- `skills/kiln/SKILL.md` — the bundled skill
