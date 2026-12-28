# hermes-journal

A daily recap of what your Hermes agent actually did — one Markdown note per day,
built from the profile's stored sessions.

## The tool

`journal_recap(date="YYYY-MM-DD", write=True, directory="")`

- `date` — the local calendar day to recap (default: today).
- `write` — `False` returns the markdown without writing a file.
- `directory` — override the journal folder for this call.

It returns `{"date", "sessions", "path", "markdown"}`. By default the note is
written to `<plugin data dir>/journal/YYYY-MM-DD.md`; set
`plugins.hermes-journal.directory` (or pass `directory`) to put the notes in your
notes folder instead.

Example note:

```markdown
# Hermes journal — 2026-12-27

3 session(s), 412 messages, 63 tool calls.

- **09:12–10:40** · Build plugins for hermes market · cli · 128 msg, 22 tool calls
- **10:41–11:02** · PR 176779 watcher · cron · 12 msg, 3 tool calls
```

To make it automatic, point a cron job at it (the tool is all it needs):

```
hermes cron add --name "Nightly journal" --schedule "55 23 * * *" \
  --prompt "Call journal_recap for today (write=True) and reply with the path."
```

## Reading the day and preserving existing notes

- **The whole day, not the newest page.** Sessions are read page by page (newest
  activity first) until the day is covered, so a day older than the newest page
  of sessions is still found.
- **Existing daily notes are kept.** The recap lives between
  `<!-- hermes-journal:start -->` and `<!-- hermes-journal:end -->` markers in the
  note. A later run refreshes only that block; anything you wrote outside the
  markers stays. A file without the markers is never modified (the call returns
  `preserved: true` and the note as it is), and an empty recap never replaces a
  note that has content.

## What it touches

- **Reads** the serving profile's session store through Hermes's own session
  reader (`services.sessions.list`, previews included) — read-only; no direct
  database access.
- **Writes** one Markdown file per day in the journal folder (the plugin's own
  data dir by default). The write goes through Hermes's write policy first.
- **Network, secrets, env:** none. Nothing is sent anywhere.
