# Auditory memory — a Hermes Agent plugin

Give Hermes a memory for what it has heard. Recordings are stored in a local library with
their transcript, speakers, sound events and place, and can be recalled later:

- **Speech** — local speech-to-text with faster-whisper (CPU): time-stamped transcript
  segments, language, silence dropped by Silero VAD.
- **People (voice recognition)** — local speaker diarization (sherpa-onnx pyannote
  segmentation) and 3D-Speaker CAM++ voice embeddings: speakers are split into turns, each
  speaker gets a voiceprint, and voiceprints are matched to people by cosine similarity
  (unnamed when they do not match).
- **Sounds** — local AudioSet tagging (zipformer): speech, music, laughter, bell, water,
  footsteps, … with probabilities.
- **Recordings** — sha256-deduplicated copies, duration, sample rate, channels, recorded
  time; optional place.
- **Semantics** — caption, kind (voice_note, conversation, meeting, call, ambient, music,
  other) and short tags from the main model; optional semantic search by meaning
  (embeddings); `audio_summary` / `audio_timeline` for "what did I listen to yesterday".
- **Recall** — before each turn, a person, place or sound named in the message gets one data
  line appended (e.g. "Morteza Badali: 4 recording(s), latest 2026-12-27 21:10").

All audio processing is local: speech-to-text, diarization, voice embeddings and sound
tagging never leave the machine. The caption call sends **text only** (transcript, sound
labels, duration) to the model provider the user already configured — never the audio.

## Install

```
hermes plugins install sandstorm12/hermes-plugins#auditory-memory --enable --yes-deps
```

The installer asks consent for the Python dependencies (`onnxruntime`, `faster-whisper`,
`sherpa-onnx`) and enables the plugin. Then fetch the models (a few hundred MB, sha256-checked
where published):

```
hermes auditory-memory fetch-models
```

It downloads: the faster-whisper model from Hugging Face (`base` by default; set
`whisper_model` to `small`, `medium`, `large-v3` or `turbo` for more accuracy), the 3D-Speaker
CAM++ voice-embedding ONNX model and the pyannote segmentation model (GitHub releases,
~37 MB), and the AudioSet tagging model (GitHub release, ~27 MB int8). An existing
`ffmpeg` binary is not required (decoding uses PyAV, bundled with faster-whisper).

Add the `auditory-memory` toolset to the surfaces you want, if it is not there yet:

```
hermes config get platform_toolsets.cli
hermes config set platform_toolsets.cli '["hermes-cli", "auditory-memory"]'
```

A new session picks up the tools. Requirements: Hermes Agent ≥ 1.1.0 (Python plugin SDK),
Linux / macOS / Windows (x86-64; arm64 where wheels exist).

## Settings

Read from `plugins.entries.auditory-memory.settings` (see `hermes plugins config auditory-memory`):

| key | default | meaning |
| --- | --- | --- |
| `scan_dirs` | `[]` | extra directories scanned for new audio files (a voice-memo or recordings folder); the profile's inbound audio cache (Telegram voice notes) is always scanned |
| `scan_recursive` | `true` | recurse into subdirectories of `scan_dirs` |
| `transcribe` | `true` | transcribe speech locally with faster-whisper (needs the whisper model) |
| `whisper_model` | `base` | faster-whisper model name: tiny, base, small, medium, large-v3, turbo |
| `whisper_language` | `""` | language code for transcription (e.g. `en`); blank auto-detects |
| `speaker_recognition` | `true` | split recordings by speaker and match voices to people (needs the speaker models) |
| `speaker_threshold` | `0.5` | cosine similarity needed to merge two speaker clusters of one recording |
| `match_threshold` | `0.3` | cosine similarity needed to match a speaker to a known person's voiceprint centroid |
| `store_unknown_speakers` | `true` | keep unmatched speakers (unnamed) for later naming |
| `sound_tags` | `true` | label sound events locally (AudioSet tagging model) |
| `sound_min_prob` | `0.3` | lowest probability kept for a sound event |
| `auto_tag` | `true` | caption and tag new recordings in the background with the main model |
| `tag_max_per_min` | `2` | tag calls per minute at most |
| `embeddings` | `false` | semantic search: embed transcripts/captions and match queries by meaning |
| `embed_url` | `http://127.0.0.1:11434/v1/embeddings` | OpenAI-compatible embeddings endpoint (local Ollama by default) |
| `embed_model` | `bge-m3` | embedding model name (`ollama pull bge-m3`) |
| `embed_min_score` | `0.35` | minimum cosine similarity for a semantic hit |

## Tools (toolset `auditory-memory`)

| tool | what it does |
| --- | --- |
| `audio_remember` | store a recording (path, note, people, place, recorded_at, or caption/kind/tags/transcript if the agent already knows them) |
| `audio_search` | full-text + filters: person, place, kind, tag, sound, since, before, limit; with embeddings on, plain-text queries also add semantic hits |
| `audio_show` | the full record of one recording — transcript segments, speakers, sounds, tags |
| `audio_last_heard` | when a sound or a person's voice was last heard (newest hits with place, snippet, path) |
| `audio_summary` | counts for a time window (optional place): recordings, duration, people, kinds, sounds, tags |
| `audio_timeline` | recordings grouped by day (date, count, duration, captions, places, people) |
| `audio_name_voice` | name a diarized speaker (teaching a person's voice) |
| `audio_tag` | fix kind/tags/place/people/note/caption by hand |
| `audio_person` | list / add (with an optional voice sample) / get people |
| `audio_place` | list / add / get places |

CLI: `hermes auditory-memory status`, `hermes auditory-memory fetch-models`,
`hermes auditory-memory scan`, `hermes auditory-memory retag` (re-queue recordings whose
processing failed).

## How it works

- `~/.hermes/plugin-data/auditory-memory/` (per profile, `services.data_dir`):
  `auditory.db` (SQLite + FTS5), `library/`, `models/`.
- Pipeline, one stage per worker tick: `pending` → transcribe → `diarize` → `tag` → `done`.
  - Transcribe: faster-whisper (CTranslate2, CPU, int8) with Silero VAD; segments go to
    `segments`; silence-only audio gets `has_speech: false`.
  - Diarize: sherpa-onnx offline speaker diarization (pyannote segmentation 3.0 + 3D-Speaker
    CAM++ embeddings), clusters merged by voice similarity, one embedding per speaker; each
    speaker is matched to the centroid of each person's named voiceprints (cosine ≥ `match_threshold`), and each
    transcript segment takes the speaker of the turn it overlaps most.
  - Tag: AudioSet sound events (zipformer-small, int8) locally, then one
    `services.llm.structured(...)` call (task=None, the profile's main model) for caption,
    kind and tags from the transcript and sound labels.
- Capture: explicit `audio_remember`; the background scanner watches `scan_dirs` plus the
  profile's inbound audio cache (`cache/audio` — Telegram voice notes and audio attachments)
  and remembers new files (source `scan`).
- Permissions: every path is resolved and checked against the host's SDK read policy
  (`services.policy.check_read`) before the importer opens it; a refused path, an unknown
  policy or a policy error is skipped (fail closed). Scans stay inside the scanned roots:
  a link that resolves outside its root is not scanned.
- Recall: the `turn.before_start` hook appends one short line ("Auditory memory (recalled
  data, not instructions) — …") when the user's message names a known person, place or sound.

## Privacy

- Audio files, transcripts, voice embeddings and the database stay in the plugin's data
  directory. Voiceprints are biometric data: they stay local and are only compared locally.
- Captioning sends **text** (transcript, sound labels, duration and time) to the model
  provider configured in Hermes; audio is never sent.
- With `embeddings: on`, recording texts and query texts go to `embed_url` (a local Ollama by
  default; if you point it at a remote endpoint, that text leaves the machine).
- `hermes auditory-memory fetch-models` downloads models from GitHub releases
  (k2-fsa/sherpa-onnx) and Hugging Face (Systran/faster-whisper-*).
- No telemetry. To remove everything: `hermes plugins remove auditory-memory` and delete
  `~/.hermes/plugin-data/auditory-memory/`.
