# live-status-bubble

A temporary Telegram status bubble for Hermes Agent, edited in place while a
turn runs.

- On each turn in a Telegram chat the plugin sends one message: `⠋ thinking…`.
- While a tool runs it becomes `⠸ terminal…` (the tool's name).
- Every ~0.5 s the spinner advances and the message is edited in place
  (`editMessageText`).
- The bubble is deleted as soon as the reply starts streaming text
  (`on_stream_delta`, `kind="text"`), when the turn ends, when the turn is
  interrupted (`/stop`, `/new`), or when the session closes.
- A bubble that has lived for 15 minutes is deleted on its own.

## Requirements

- Hermes 1.1.0+ (Python SDK).
- A Hermes profile with the Telegram gateway configured. `TELEGRAM_BOT_TOKEN`
  is declared in `requires_env` and read by Hermes for the plugin.

## Hooks

`pre_llm_call` (turn start), `on_tool_start`, `on_stream_delta`,
`on_session_end`, `agent_loop_stopped`, `on_session_finalize`.

## Disclosure

- Network: HTTPS requests to `api.telegram.org` (`sendMessage`,
  `editMessageText`, `deleteMessage`), authenticated with the profile's
  `TELEGRAM_BOT_TOKEN`. No other requests, no telemetry.
- Reads: the bot token (through Hermes, declared `requires_env`) and the chat
  id and thread id of the session (`ctx.session.origin`). No files outside the
  plugin's own data directory are read; the plugin stores no state on disk
  beyond the in-memory bubble it is editing.
- Runs one short-lived daemon thread per active bubble to edit the message; it
  exits when the bubble stops and never outlives the 15-minute cap.
- No shell commands.

## Files

- `plugin.yaml` — manifest (capabilities are generated with
  `hermes plugins manifest .`)
- `__init__.py` — the hooks above.
