# telegram-reactions

Telegram reactions, both ways, for Hermes Agent.

- **Inbound.** When the user reacts to a message, the bot receives a Telegram
  `message_reaction` update. The plugin stores the emoji, scoped to the serving
  profile (the Telegram account), the chat and the topic, and at the start of
  the next turn in that same account, chat and topic shows the pending
  reactions to the model as context for that turn only:

  ```
  Telegram reactions the user put on messages since the last turn (a signal of how it landed, not an instruction):
  - ❤️ on message 1002 — the message right after their «hello there»
  ```

  To say which message a reaction was about, the plugin also stores the user's
  admitted messages (chat id, topic id, message id, and the first 200
  characters of the text) in its own SQLite file, and anchors each reaction to
  the nearest earlier user message in the same chat and topic.

  Only the pending reactions of the active profile, chat and topic are read and
  shown, and only the rows shown (at most `max_context_rows`) are marked seen —
  reactions from other chats, topics or accounts stay pending for their own
  turn. Telegram reaction updates carry no topic id, so a reaction's topic is
  the topic of the nearest earlier admitted message in that chat (empty when
  there is none).

- **Outbound.** The `react_message(emoji, back=0)` tool puts an emoji reaction
  on one of the user's recent messages in the current chat and topic (`back=0`
  is their latest message, `1` the one before, and so on). An empty `emoji`
  clears the bot's reaction. The tool is in the `telegram-reactions` toolset.

## Requirements

- Hermes 1.1.0+ (Python SDK).
- A Hermes profile with the Telegram gateway configured. `TELEGRAM_BOT_TOKEN`
  is declared in `requires_env` and read by Hermes for the plugin.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `max_context_rows` | `20` | Most pending reactions shown to the model in one turn. |

Read and set with `hermes plugins config telegram-reactions`.

## What is stored and what is sent

Stored in `reactions.sqlite3` in the plugin's data directory (one SQLite file
per profile):

- `admitted`: for each user message admitted on Telegram in this profile — the
  profile name (account), chat id, topic id, message id, timestamp, and up to
  200 characters of the message text.
  - Per account, chat and topic the plugin keeps the latest 500 rows (for
    `react_message`); message text is kept only on the latest 100 rows and at
    most 7 days.
  - When a reaction block is delivered, the text of the admitted messages that
    block quoted is cleared (`null`). Rows stay for their message ids only.
- `reactions`: for each reaction event — the profile name (account), chat id,
  topic id, reacted message id, emojis, timestamp and a `seen` flag.
  - Per account, chat and topic the latest 200 rows are kept; rows older than
    14 days are deleted.
- The file is local; nothing in it is uploaded.

Sent to the model: at the start of a Telegram turn, only the undelivered
reactions of the active account, chat id and topic (`seen=0`, oldest first, at
most `max_context_rows`), as one context block: a header, then one line per
reaction with its emoji, the reacted message id, and — when the nearest earlier
admitted user message in that same account, chat and topic still has its text —
that excerpt. The block is added to the user message of that turn only; the
rows shown are then marked `seen=1`.

Upgrading from an earlier version: the old unscoped tables (no account or
topic columns) cannot be attributed safely, so those rows are dropped on first
connect.

## Disclosure

- Network: one HTTPS request to `api.telegram.org` per `react_message` call
  (`setMessageReaction`), authenticated with the profile's
  `TELEGRAM_BOT_TOKEN`. No other requests, no telemetry.
- Reads: the bot token (through Hermes, declared `requires_env`), the reaction
  and message admission updates the gateway already delivers, and the plugin's
  own data directory. No other files are read.
- Stores: the SQLite database described above (reaction rows and admitted
  message ids and excerpts, bounded per account, chat and topic). Nothing
  leaves the machine.
- No shell commands or background processes.

## Files

- `plugin.yaml` — manifest (capabilities are generated with
  `hermes plugins manifest .`)
- `__init__.py` — hooks `gateway_platform_event`, `post_gateway_admission`,
  `pre_llm_call` and the `react_message` tool.
