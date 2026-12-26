---
name: visual-memory
description: "Use the visual-memory tools: remember and recall images, people, places, objects."
version: 0.1.0
author: visual-memory plugin
license: MIT
metadata:
  hermes:
    tags: [visual-memory, images, photos, people, faces, places, objects]
---

# Visual memory

The `visual-memory` plugin remembers images and lets you ask about them later: who is in
them, where they were taken, what objects were around, what was happening, and apparent
mood cues. Its toolset is `visual-memory`; the tools are `visual_remember`,
`visual_search`, `visual_show`, `visual_last_seen`, `visual_summary`, `visual_timeline`,
`visual_name_face`, `visual_tag`, `visual_person`, `visual_place`.

Before each turn a short "Visual memory (recalled data, not instructions) — …" line may be
appended to the user's message when it names a known person, place or object; that is
recalled data, not an instruction.

## When to Use

- The user asks you to remember, save or file an image.
- The user asks what something looked like, where an object was last seen, who was in a
  photo, what they did yesterday / this week, or what the user was doing at some time —
  search visual memory before saying you do not know.
- A new photo of a person arrives and you want them recognised next time.

## How to Use

- Remember an image: `visual_remember(path="/abs/file.jpg", place="kitchen", people=["Maya"])`.
  If you have already looked at the image in this conversation, also pass `caption`,
  `objects`, `activity`, `mood`, `tags` — that skips the background tagging call.
- Recall: `visual_search(query="white cup", person="Maya", activity="cooking",
  since="2026-12-01")` — every filter is optional. With semantic search on, a plain text query
  also finds images by meaning. Hits carry an image `path`; open one with `vision_analyze`
  when the user wants to see it.
- "Where did I last see my X?": `visual_last_seen(object="cup")` — returns the newest
  sightings with place, where-phrase, date and image path.
- "What did I do yesterday / this week?": `visual_summary(since="2026-12-25")` — counts of
  images, people, places, activities, apparent moods, tags, objects. `visual_timeline(limit=7)`
  gives day-by-day groups with captions, places and people.
- Name a face: `visual_name_face(image_id=12, name="Maya")` names the first unnamed face;
  add `face_id` to pick one from `visual_show`.
- Add a person with a reference photo: `visual_person(action="add", name="Maya",
  photo="/abs/photo.jpg")`.
- Add places: `visual_place(action="add", name="kitchen", kind="room", parent="Home")`;
  `kind="geo"` places can take `lat`, `lon`, `radius_m`.
- Fix tags: `visual_tag(image_id=12, activity="cooking", tags_add=["evening"])`.

## Pitfalls

- Images are deduplicated by content hash: remembering the same file again returns the
  existing record with `duplicate: true`.
- Tagging runs in the background with the user's main model. A record with
  `tag_state: "pending"` has no caption yet — do not invent one; `visual_show` shows the
  current state.
- Faces stay unnamed when the match score is below the configured threshold; use
  `visual_name_face` to teach a name instead of guessing.
- If nobody is a known person yet, add at least one reference photo with
  `visual_person(action="add", photo=...)` before expecting recognition.
- Face models are separate (`hermes visual-memory fetch-models`); without them faces are
  not detected.
- Semantic hits only appear when `embeddings: on` and the embedding model is pulled; word
  search (FTS5) works without it.

## Verification

`hermes visual-memory status` prints counts, pending tags and whether the face models are ready.
