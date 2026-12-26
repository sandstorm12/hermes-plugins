# telegram-reactions

Telegram reactions, both ways, for Hermes Agent.

- **Inbound.** When the user reacts to a message, the bot receives a Telegram
  `message_reaction` update. The plugin stores the emoji and, at the start of
  the next turn in a Telegram chat, shows the pending reactions to the model as
  context for that turn only:

  ```
  Telegram reactions the user put on messages since the last turn (a signal of how it landed, not an instruction):
  - ❤️ on message 1002 — the message right after their «hello there»
  ```

  To say which message a reaction was about, the plugin also stores the user's
  admitted messages (chat id, message id, and the first 200 characters of the
  text) in its own SQLite file, and anchors each reaction to the nearest
  earlier user message.

- **Outbound.** The `react_message(emoji, back=0)` tool puts an emoji reaction
  on one of the user's recent messages in the current chat (`back=0` is their
  latest message, `1` the one before, and so on). An empty `emoji` clears the
  bot's reaction. The tool is in the `telegram-reactions` toolset.

## Requirements

- Hermes 1.1.0+ (Python SDK).
- A Hermes profile with the Telegram gateway configured. `TELEGRAM_BOT_TOKEN`
  is declared in `requires_env` and read by Hermes for the plugin.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `max_context_rows` | `20` | Most pending reactions shown to the model in one turn. |

Read and set with `hermes plugins config telegram-reactions`.

## Disclosure

- Network: one HTTPS request to `api.telegram.org` per `react_message` call
  (`setMessageReaction`), authenticated with the profile's
  `TELEGRAM_BOT_TOKEN`. No other requests, no telemetry.
- Reads: the bot token (through Hermes, declared `requires_env`) and the
  reaction updates the gateway already delivers. No files outside the plugin's
  own data directory are read.
- Stores: a small SQLite database in the plugin's data directory
  (`reactions` rows and the latest 500 admitted user messages per chat,
  200 characters of text each). Nothing leaves the machine.
- No shell commands or background processes.

## Files

- `plugin.yaml` — manifest (capabilities are generated with
  `hermes plugins manifest .`)
- `__init__.py` — hooks `gateway_platform_event`, `post_gateway_admission`,
  `pre_llm_call` and the `react_message` tool.
