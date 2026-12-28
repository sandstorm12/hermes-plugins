# hermes-plugins

Hermes Agent plugins by sandstorm12.

| Plugin | What it does |
|---|---|
| [`telegram-reactions`](telegram-reactions/) | Passes Telegram reactions both ways: the emoji the user puts on a message reaches the model as context at the next turn, and a `react_message` tool lets the model react to the user's message. |
| [`live-status-bubble`](live-status-bubble/) | Shows one temporary Telegram message ("⠋ thinking…", then the current tool) edited in place while a turn runs, deleted when the reply starts or the turn ends. |
| [`visual-memory`](visual-memory/) | Visual memory: remembers images with the people (local ONNX face recognition), places, objects, activities and apparent mood cues in them; `visual_search`, `visual_last_seen` ("where did I last see my cup?"), `visual_remember`, people/places tools. Tagging runs on your main model; no local VLM or GPU. |
| [`kiln`](kiln/) | Long-running commands in their own systemd --user units (`systemd-run`), with one live progress line edited in place in the chat (elapsed, last log line, GPU) and a final exit line; `kiln_start`, `kiln_status`, `kiln_log`, `kiln_stop`, `kiln_list`. Linux only. |

The two Telegram plugins need a Hermes profile with the Telegram gateway
configured — they use the same `TELEGRAM_BOT_TOKEN` the gateway uses (declared
in `requires_env`; Hermes reads it for the plugin, the plugin never opens
`.env`). All three are written against the Hermes Python SDK (`hermes_sdk`), so
they need Hermes 1.1.0 or newer.

## Install

From the plugin catalog (once listed):

```
hermes plugins install telegram-reactions --enable --yes-deps
hermes plugins install live-status-bubble --enable --yes-deps
hermes plugins install visual-memory --enable --yes-deps
```

Or straight from this repository:

```
hermes plugins install sandstorm12/hermes-plugins#telegram-reactions --enable
hermes plugins install sandstorm12/hermes-plugins#live-status-bubble --enable
hermes plugins install sandstorm12/hermes-plugins#visual-memory --enable --yes-deps
```

`visual-memory` needs its face models after install (downloads the ~289 MB buffalo_l
archive, keeps two models ~180 MB, sha256-verified):

```
hermes visual-memory fetch-models
```

Each plugin's tools appear in new sessions; hooks reload in the running gateway
when the plugin is enabled. See each plugin's README for settings and details.

## Licence

MIT
