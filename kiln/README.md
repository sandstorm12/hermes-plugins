# kiln

Long-running commands in their own systemd --user units, with one live
progress line edited in place in the chat.

The name is the picture: you fire something in the kiln and watch it through
the peephole.

- `kiln_start` launches the job through Hermes's own terminal tool: the launch is
  a `bash -c` terminal command, so Hermes's terminal command guards — the hardline
  floor, user deny rules, permanent allowlist, dangerous-pattern scan, smart
  approval and the human approval prompt — run on the command (and on the
  `systemd-run` line that starts it) before anything is launched. In practice
  Hermes's shell-flag rule flags a `bash -c` command, so the first launch asks
  for approval (CLI panel or gateway card); an approval the user saves as
  "always" remembers Hermes's own pattern key. A blocked or denied launch never
  starts a unit. An approved launch runs
  `systemd-run --user --unit=kiln-<name>-xxxx` in the configured terminal
  backend: its own cgroup (outside Hermes's 4 GiB worker scope), surviving a
  gateway restart. stdout and stderr go to one new log file created for the job.
- The command text is passed to `/bin/bash -c` as one argument, unchanged:
  no wrapper is appended to it, so quotes, `%` specifiers, newlines,
  `exit` and trailing comments mean exactly what they say. The exit code is
  read from systemd (`ExecMainStatus` / `Result`).
- Every `progress_every` seconds (180 by default) the plugin posts one line
  into the chat where the job was started and edits it in place:

      ⏳ 22:40 — actor · 12m · 8/20 [40%] · GPU 44% · 11.8/24 GB

  The time is the clock, then the job name, elapsed time, the last non-empty
  line of the log (tqdm bars read well), and GPU use when `nvidia-smi` is
  present.
- When the job exits the line becomes `✓ actor — exit 0 · 1h 12m`, or
  `✗ actor — exit 137 · 3m · <last log line>`; after `kiln_stop` it is
  `■ actor — stopped · 2m`.
- The command runs in `workdir` (default: the conversation's directory).
  Name an absolute interpreter path (e.g. a conda env's python) — a login
  shell's PATH applies, no env is activated for you.

## Tools

| Tool | What it does |
|---|---|
| `kiln_start(command, name="", workdir="", every=0)` | Check the command with Hermes's command guard, then start a job; returns its record at once. `name` is the handle (default `job-xxxx`), `every` overrides the progress interval for this job. |
| `kiln_status(name)` | State (`running` / `done`), exit code, elapsed, last log line. Re-checks systemd, so it is right after a gateway restart too. |
| `kiln_log(name, lines=40)` | Tail of the job's log file. |
| `kiln_stop(name)` | `systemctl --user stop` the unit. |
| `kiln_list(include_done=false)` | Running jobs; finished ones too when asked. |

A bundled skill (`kiln:kiln`) tells the agent when and how to use them.

## Requirements

- Linux with a systemd --user session (`systemd-run`, `systemctl`) on the
  local host that runs Hermes, with the terminal tool available in the session
  (the launch runs through it) and the local terminal backend.
- Hermes 1.1.0+ (Python SDK). `plugins.isolation: in_process` (the default):
  a hosted plugin cannot call the terminal tool.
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
- The approval prompt is the one Hermes shows for terminal commands: a
  `bash -c` launch is flagged by Hermes's shell-flag rule and waits for the
  user in a CLI chat or gateway chat, is auto-approved by smart mode when
  smart mode approves it, and is refused in unattended runs unless the
  profile's `approvals.*_mode` says otherwise. `--yolo` /
  `approvals.mode: off` bypass the approval layers by Hermes's design; the
  hardline floor still refuses what it always refuses.
- Logs live only in the plugin's own `logs/<unit>.log`; there is no option
  to write a job's output to another file, and a job record pointing
  anywhere else is not read.

## Disclosure

- Runs `systemctl --user show|stop|reset-failed` for the plugin's own
  `kiln-*` units, and `nvidia-smi` when installed.
- Starts each job by calling Hermes's terminal tool
  (`services.tools.call("terminal", ...)`) with the `bash -c` launch line, so
  Hermes's terminal command policy and approval prompt apply; no subprocess of
  its own for the launch.
- Executes the command the model passes, under `/bin/bash -c`, as the user
  running Hermes, in the transient `kiln-*` systemd --user unit.
- Writes `jobs.json` and `logs/<unit>.log` (created for the job, mode 0600)
  in the plugin's data directory, and reads only those log files it created.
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
- `core.py` — terminal launch, systemd calls, job records, log tail, progress/final lines
- `skills/kiln/SKILL.md` — the bundled skill

