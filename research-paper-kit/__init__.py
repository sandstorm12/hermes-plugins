"""Research-paper workflow skills for Hermes.

Five read-only skills the agent loads by name:

- research-paper-kit:paper-submission-review — vet a draft before submission
- research-paper-kit:overleaf-venue-conversion — convert a paper to another venue's format
- research-paper-kit:paper-revision-planning — turn reviews into a dated revision plan
- research-paper-kit:related-work — related-work snowballing and novelty-collision checks
- research-paper-kit:ablation-planner — plan the ablations a claim needs

No tools, no network, no storage: the plugin only publishes the skill files in
`skills/` (read-only; they never enter the user's skills directory).
"""
from __future__ import annotations

from hermes_sdk import Plugin

plugin = Plugin()

_SKILLS = (
    ("paper-submission-review",
     "Vet a paper draft before arXiv/venue submission: claims vs evidence, page limits, references."),
    ("overleaf-venue-conversion",
     "Copy a paper into another venue's format (ICLR <-> ICML), build it and check the PDF."),
    ("paper-revision-planning",
     "Turn reviewer feedback into a dated, cited revision plan."),
    ("related-work",
     "Related-work snowballing and novelty-collision checks."),
    ("ablation-planner",
     "Plan the ablation studies the main results and the claim need."),
)

for _name, _description in _SKILLS:
    plugin.skill(_name, f"skills/{_name}/SKILL.md", _description)
