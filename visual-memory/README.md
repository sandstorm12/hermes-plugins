# Visual memory — a Hermes Agent plugin

Give Hermes a memory for what it has seen. Images are stored in a local library with the
people, places, objects, activities and apparent mood cues in them, and can be recalled later:

- **People** — local face recognition (ONNX, CPU): a person is a name plus at least one
  reference photo; faces in new images are matched by cosine similarity and stay unnamed when
  they do not match.
- **Places** — room-level places (kitchen, desk, window, …) and geo places (lat/lon/radius).
- **Images** — sha256-deduplicated copies, thumbnail, EXIF time and GPS.
- **Objects** — "where did I last see my cup?" → `visual_last_seen`.
- **Semantics** — caption, activity, apparent-mood cues, short tags; optional semantic search
  by meaning (embeddings); `visual_summary` / `visual_timeline` for "what did I do yesterday".
- **Recall** — before each turn, a person, place or object named in the message gets one data
  line appended (e.g. "Morteza Badali: 5 image(s), latest 2026-12-26 05:01").

Tagging (caption, objects, activity, mood, tags) runs on **the main model** through Hermes's own
LLM service (`services.llm.structured`, `task=None`): no local vision model, no GPU, no extra
API key. Image files, faces and vectors never leave the machine; only a downscaled copy
(≤ 768 px JPEG) goes to the model provider the user already configured.

## Install

```
hermes plugins install sandstorm12/hermes-plugins#visual-memory --enable --yes-deps
```

The installer asks consent for the Python dependency (`onnxruntime`) and enables the plugin.
Then fetch the face models (downloads the InsightFace buffalo_l archive, ~289 MB, and keeps two
ONNX face models, ~180 MB; sha256-verified):

```
hermes visual-memory fetch-models
```

Add the `visual-memory` toolset to the surfaces you want, if it is not there yet:

```
hermes config get platform_toolsets.cli
hermes config set platform_toolsets.cli '["hermes-cli", "visual-memory"]'
```

A new session picks up the tools. Requirements: Hermes Agent ≥ 1.1.0 (Python plugin SDK),
Linux / macOS / Windows.

## Settings

Read from `plugins.entries.visual-memory.settings` (see `hermes plugins config visual-memory`):

| key | default | meaning |
| --- | --- | --- |
| `scan_dirs` | `[]` | extra directories scanned for new images (a camera dir, a photo folder); the profile's inbound image caches are always scanned |
| `scan_recursive` | `true` | recurse into subdirectories of `scan_dirs` |
| `face_recognition` | `true` | run face detection/recognition (needs the models) |
| `face_threshold` | `0.45` | cosine similarity needed to put a name on a face |
| `store_unknown_faces` | `true` | keep unmatched faces (unnamed) for later naming |
| `auto_tag` | `true` | tag new images in the background with the main model |
| `tag_max_per_min` | `2` | tag calls per minute at most |
| `tag_image_max_px` | `768` | image size sent to the model for tagging |
| `geo` | `true` | store EXIF GPS coordinates |
| `embeddings` | `false` | semantic search: embed captions/tags and match queries by meaning |
| `embed_url` | `http://127.0.0.1:11434/v1/embeddings` | OpenAI-compatible embeddings endpoint (local Ollama by default) |
| `embed_model` | `bge-m3` | embedding model name (`ollama pull bge-m3`) |
| `embed_min_score` | `0.35` | minimum cosine similarity for a semantic hit |

## Tools (toolset `visual-memory`)

| tool | what it does |
| --- | --- |
| `visual_remember` | store an image (path, note, people, place, taken_at, or caption/objects/activity/mood/tags if the agent already saw it) |
| `visual_search` | full-text + filters: person, place, activity, mood, tag, since, before, limit; with embeddings on, plain-text queries also add semantic hits |
| `visual_show` | the full record of one image |
| `visual_last_seen` | where an object was last seen (newest sightings with place, where-phrase, date, image path) |
| `visual_summary` | counts for a time window (optional place): images, people, places, activities, moods, tags, objects, sample ids |
| `visual_timeline` | images grouped by day (date, count, captions, places, people) |
| `visual_name_face` | name a detected face (teaching a person's face) |
| `visual_tag` | fix activity/mood/tags/place/people/note by hand |
| `visual_person` | list / add (with an optional reference photo) / get people |
| `visual_place` | list / add (room or geo) / get places |

CLI: `hermes visual-memory status`, `hermes visual-memory fetch-models`, `hermes visual-memory scan`,
`hermes visual-memory retag` (re-queue images whose tagging failed).

## How it works

- `~/.hermes/plugin-data/visual-memory/` (per profile, `services.data_dir`): `visual.db`
  (SQLite + FTS5), `library/`, `thumbs/`, `models/`.
- Faces: SCRFD `det_10g.onnx` + ArcFace `w600k_r50.onnx` via `onnxruntime` on CPU;
  5-point similarity alignment to the 112×112 ArcFace template; 512-d embeddings.
- Tagging: one `services.llm.structured(...)` call per image (caption, ≤12 objects with a
  where-phrase, activity enum, mood enum + confidence, ≤8 tags); queued and rate-limited. A
  record with `tag_state: "pending"` has not been tagged yet. If the current main model route
  does not accept images, the job stays pending and the record says why in `tag_error`.
- Semantic search: with `embeddings: on`, each image's caption/tags/objects/people/place is
  embedded (local Ollama by default) into `image_embeddings`; a plain-text query is embedded and
  cosine-matched above `embed_min_score`, added after the word (FTS5) hits.
- Capture: explicit `visual_remember`; a `tool.finished` hook queues a local image that
  `vision_analyze` read successfully and the SDK read policy permits (source `seen`); the
  background scanner watches `scan_dirs` plus the profile's inbound image caches (`cache/images`
  for Telegram, `images` for CLI pastes) and remembers new files (source `scan`).
- Permissions: every path is resolved and checked against the host's SDK read policy
  (`services.policy.check_read`) before the importer opens it; a refused path, an unknown
  policy or a policy error is skipped (fail closed). Scans stay inside the scanned roots:
  a link that resolves outside its root is not scanned.
- Recall: the `turn.before_start` hook appends one short line ("Visual memory (recalled data,
  not instructions) — …") when the user's message names a known person, place or object.

## Privacy

- Images, thumbnails, face embeddings and the database stay in the plugin's data directory.
- Tagging sends a ≤ 768 px JPEG **and the photo's time string** to the model provider configured
  in Hermes; nothing else leaves the machine for a tag call.
- With `embeddings: on`, image texts and query texts go to `embed_url` (a local Ollama by default;
  if you point it at a remote endpoint, that text leaves the machine).
- `hermes visual-memory fetch-models` downloads the InsightFace buffalo_l archive from GitHub.
- No telemetry. To remove everything: `hermes plugins remove visual-memory` and delete
  `~/.hermes/plugin-data/visual-memory/`.

## Development

```
hermes plugins manifest .          # refresh provides_tools / provides_hooks
hermes plugins validate . --require-sdk
hermes plugins doctor .
```

Tests use the offline SDK harness (`hermes_sdk.testing.TestHost`) and run under Hermes's
interpreter (the one that has `hermes_sdk`): `python -m pytest tests/test_visual_memory.py`.
