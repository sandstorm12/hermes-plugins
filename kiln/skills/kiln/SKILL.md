---
name: kiln
description: "Use kiln_start for long-running work on this host: live progress in the chat."
version: 0.1.0
author: kiln plugin
license: MIT
metadata:
  hermes:
    tags: [kiln, systemd, background-jobs, progress, gpu, training]
---

# kiln

Run long commands on the machine that runs Hermes, and keep the chat posted
while they run. A kiln job is a transient systemd --user unit: it is outside
the Hermes worker cgroup (no 4 GiB cap), it survives a gateway restart, and
its stdout/stderr go to one log file.

Tools (toolset `kiln`): `kiln_start`, `kiln_status`, `kiln_log`, `kiln_stop`,
`kiln_list`.

## When to Use

- A command will take more than a minute or two: training, simulation, a long
  scrape, a render, a large build, a test suite.
- The user asked to "run it in the background and tell me how it goes".
- Not for quick commands (a few seconds: just use the terminal) and not for
  remote/SSH hosts (kiln only starts units on this host).

## How to Use

- `kiln_start(command="…", name="actor", workdir="/path/to/repo")` — launches
  through Hermes's terminal tool, so the terminal command guard and approval
  prompt apply (the launch is a `bash -c` command, so Hermes's shell-flag rule
  asks for approval on first use), then returns the job record at once. A
  command the guard refuses or the user denies is not started; report its
  message to the user. `name` is your handle; without it the job is
  `job-xxxx`. `every` sets the progress interval in seconds (default 180).
- In a gateway-hosted chat (Telegram, Discord, ...) the plugin posts one line
  into this conversation every interval and edits it in place:
  `⏳ 22:40 — actor · 12m · 8/20 [40%] · GPU 44% · 11.8/24 GB`.
  It becomes `✓ actor — exit 0 · 1h 12m` or `✗ actor — exit 137 · 3m · <last
  log line>` when the job exits, or `■ actor — stopped · 2m` after
  `kiln_stop`.
- `kiln_status(name)` — state, exit code, elapsed, last log line.
- `kiln_log(name, lines=40)` — tail the log (a traceback, numbers).
- `kiln_stop(name)` — stop it (the cgroup is stopped).
- `kiln_list()` — running jobs; `include_done=true` for finished ones.

## Command Shape

The command runs under `/bin/bash -c` in `workdir` (default: the
conversation's directory), unchanged, with the login environment — a conda
env is not activated for you. Name an absolute interpreter:

    kiln_start(command="env -u PYTHONPATH /home/<user>/miniconda3/envs/<env>/bin/python -u train.py --config cfg.yaml", name="train", workdir="<repo>")

Long runs should print progress (a tqdm bar) — the last log line is what the
chat line shows. The output goes to a new log file the plugin creates for
the job (`logs/<unit>.log` in its data dir); there is no `log` option.

## After a Gateway Restart

The unit is independent of Hermes: the job keeps running and `kiln_status` /
`kiln_log` still answer. Only the live chat line stops, because its thread
lived in the gateway process; start the next job through `kiln_start` again
to get a line again.
