# hermes-plugins

Two small plugins for the Hermes Agent Telegram gateway.

| Plugin | What it does |
|---|---|
| [`telegram-reactions`](telegram-reactions/) | Passes Telegram reactions both ways: the emoji the user puts on a message reaches the model as context at the next turn, and a `react_message` tool lets the model react to the user's message. |
| [`live-status-bubble`](live-status-bubble/) | Shows one temporary Telegram message ("⠋ thinking…", then the current tool) edited in place while a turn runs, deleted when the reply starts or the turn ends. |

Both need a Hermes profile with the Telegram gateway configured — they use the
same `TELEGRAM_BOT_TOKEN` the gateway uses (declared in `requires_env`; Hermes
reads it for the plugin, the plugin never opens `.env`). Both are written
against the Hermes Python SDK (`hermes_sdk`), so they need Hermes 1.1.0 or newer.

## Install

From the plugin catalog (once listed):

```
hermes plugins install telegram-reactions --enable --yes-deps
hermes plugins install live-status-bubble --enable --yes-deps
```

Or straight from this repository:

```
hermes plugins install sandstorm12/hermes-plugins#telegram-reactions --enable
hermes plugins install sandstorm12/hermes-plugins#live-status-bubble --enable
```

Each plugin's tools appear in new sessions; hooks reload in the running gateway
when the plugin is enabled.

## Licence

MIT
