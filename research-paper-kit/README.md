# research-paper-kit

Research-paper workflow skills for Hermes Agent — five read-only skills, no tools,
no network, no storage.

| Skill | Use it for |
| --- | --- |
| `paper-submission-review` | Vetting a draft before arXiv/venue submission: claims vs evidence, page limits, references, figures |
| `overleaf-venue-conversion` | Copying a paper into another venue's format (ICLR <-> ICML), building it and checking the PDF |
| `paper-revision-planning` | Turning reviewer feedback into a dated, cited revision plan |
| `related-work` | Related-work snowballing (OpenAlex / Semantic Scholar / arXiv) and novelty-collision checks |
| `ablation-planner` | Planning the ablation studies the main results and the claim need |

## Install

```
hermes plugins install research-paper-kit
hermes plugins enable research-paper-kit
```

The skills are listed by `skills_list` and load by their namespaced names:

```
skill_view("research-paper-kit:paper-submission-review")
skill_view("research-paper-kit:overleaf-venue-conversion")
```

## What it touches

- **Files:** only its own skill files. The skills are read-only — they do not
  enter `~/.hermes/skills/` and cannot be edited with `skill_manage`.
- **Network:** none from the plugin. Two skills describe network lookups the
  agent may run itself (arXiv / OpenAlex / Semantic Scholar / Crossref calls in
  `related-work`, and a web search in `paper-submission-review`); those are the
  agent's normal tools, not plugin code.
- **Storage / secrets / env:** none.

## Credits and licence

`ablation-planner` is adapted from the `ablation-planner` skill in
[wanshuiyin/Auto-claude-code-research-in-sleep](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep)
(MIT License, Copyright (c) 2026 wanshuiyin); the upstream licence text is in
`skills/ablation-planner/LICENSE`. The other skills and this plugin are MIT,
Copyright (c) 2026 sandstorm12.

## Why these five

They are the workflow a paper actually goes through after the first draft: check
it before submission, move it to another venue's template, turn the reviews into
a plan, find the related work you are missing, and plan the ablations a claim
needs. Each skill is written as instructions for the agent — no bundled code runs
except `related-work/scripts/snowball.py`, a small read-only helper that queries
public paper APIs (no keys, no writes).
