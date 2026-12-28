---
name: paper-revision-planning
description: "Use when turning reviews into a dated revision plan."
version: 1.0.0
author: Clarisse
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [research, paper, revision, reviewers, experiments, planning]
    category: research
---

# Paper Revision Planning

Turning reviews into a dated list of work that can actually be finished before the
next deadline. The plan is a schedule, not a wish list, and half its job is
deciding what gets cut.

## When to Use

Load this when he brings reviewer reports, a reject decision, or a resubmission
target and asks for a plan, a revision list, an experiment schedule, or "what
should we change for the second submission". Also when he asks where a token,
model, or compute budget should go while a resubmission is live, and when he
reorders an existing plan and asks for the list again — treat the reorder as a
decision, apply it, and hand back the corrected list rather than re-arguing the
old one.

Not for pre-upload vetting of the PDF (`paper-submission-review`), and not for a
weekly personal reset (`weekly-review-planning`).

Per-axis checklist (what to vary, measure, and count as an answer — goal coverage, task
breadth, visual conditions, privileged state, attribution, the mechanism claim, baselines,
reporting): `references/reviewer-concern-checklist.md`.

## Answer shape (always)

1. **Numbered list first.** Each item one line: the work, the effort, the date or
   the gate it unlocks. He will reorder it and ask for the list again — the list
   is the deliverable, so hand it over clean every time instead of rebuilding it
   inside prose.
2. **Plain words.** When he asks for simpler language, the fix is short sentences
   and concrete nouns: "Rebuild the training loop", not "refactor the training
   infrastructure to accommodate the sampling distribution". Verbs for the work,
   not nouns for the category. Cut any sentence that only sounds like work.
3. **Caveats after the list**, one short block each, attached to the item it
   changes — not a second essay restating the list.
4. **Name what is cut and why.** A plan with no cut list is a plan that will not
   finish.
5. Close with the single thing that must happen first, if it is not obvious.

## Reading the venue's reviews

When the reviews live on OpenReview:

- Find the forum id with the search endpoint — `curl "https://api2.openreview.net/notes/search?term=<url-encoded title>&limit=5"` returns the note whose `id`/`forum` is the paper's forum.
- OpenReview then gates the per-paper notes (`/notes?forum=<id>`) and the forum page behind a browser challenge (`ChallengeRequiredError`, 403, or a "Verifying your browser" page): it wants a signed-in account or a human click. Do not hunt for a bypass — say so, and read them from the mirrors instead.
- The mirrors carry the full text: `web_search` the exact title + "openreview"; results from potentialpaper.com/s/<n> and acceptodds.com/papers/<venue><year>-<n> reproduce each reviewer's summary, strengths, weaknesses, questions, the author replies, the AC meta-review and the decision line, with the rating/confidence/soundness numbers.
- Read all of it before summarising: each score beside its text (a high soundness with a 1 is a scope objection, not a correctness one), what the rebuttal answered and what it did not, and the meta-review — that paragraph names what the AC treats as load-bearing. Check the venue and year on the page so another year's forum is not misread as this one's.

## Procedure

1. **Extract the question behind each review.** Read the score next to the text: a
   reviewer who rates soundness 3 and then votes 1 has a scope objection, not a
   correctness objection. One line per reviewer: their question, in their terms.
2. **Check what the rebuttal actually answered.** The most expensive failure in a
   resubmission is a rebuttal that answered a neighbouring question — the same
   reviewer asks again and it now reads as evasion. Say which questions are still
   genuinely open, in the reviewer's words.
3. **Split mandatory from exploratory.** Mandatory = kills a specific objection a
   specific reviewer raised. Exploratory = the interesting unknown. Mandatory
   first; the interesting work is what gets cut.
4. **Put a cheap gate first.** One probe that runs on a checkpoint that already
   exists, needs no new training, and can cancel the rest of the plan. Half a
   day, CPU. It is the only item whose result can invalidate the others, so it
   goes first and it is not optional.
5. **Decide every arm before launching anything.** Isolation is the run matrix.
   If the run list is built as "the model" and only later becomes "the ablation",
   the second budget does not exist. Write the factorial table, mark which cells
   already have numbers from v1, launch from that table.
6. **Pre-commit the reading of each cell**, including the one that would demote
   the current headline to a supporting role. Deciding the interpretation after
   seeing the numbers is how a paper ends up arguing with its own data.
7. **Merge items that cannot be separated.** A comparison against an external
   method needs a shared benchmark to exist, so "external baselines" and "new
   environments" are one work item. Look for this in every plan: something near
   the end is usually blocked by something near the start that was scoped as
   optional.
8. **Time-box reproductions of external methods.** Three days; success means a
   number from released code on the shared task, not a faithful reimplementation.
   A botched reproduction of someone else's method reads as incompetence, not as
   a property of their method. Fall back to citing their reported numbers with
   the protocol difference stated in one sentence.
9. **Schedule against the runs, not the code.** Compute is the long pole: write
   code during the week already lost to course or marking work, launch the moment
   the matrix exists, analyse while the GPUs are busy.
10. **Freeze experiments about a week before the deadline** and keep the last
    week for writing. The abstract claims the final result, so the go/no-go on the
    headline lands a month before the abstract, not days before it.

## Sizing a token or model budget

When he asks what a large token budget should be spent on while a resubmission is
live, the answer is the mandatory list from the reviews in this skill's order, not
a new workstream. Lead with the item that can cancel the rest (the cheap probe on
an existing checkpoint), then the fix for the loudest objection, then the baseline
or comparison that already exists half-built. Close with the one call only he can
make — usually the venue.

- **The tokens go to the non-compute half.** Tokens buy the plan, the reading of
  the runs, the writing and the claim–evidence audit; they do not buy GPU hours,
  which are the scarce thing. Say that in one line instead of pricing a plan in
  tokens.
- **Check what the reading already settled.** A reading map, a prior-art collision
  table and a senior review are days of work — when they are done, say so plainly
  and name the half that is still missing (runs, pages).
- **Check the deadline is live first.** The goal row in `Goals & Tasks.md` and the
  paper's vault note can disagree on whether the venue is decided; quote the days
  conditionally and make the venue call the closing question rather than picking
  one source for him.
- **Match the baseline list to the reviewers' words.** A standard-RL baseline
  (PPO / DQN / SAC) is not a goal-reaching baseline; a review that asks for visual
  goal-reaching baselines is not answered by one. Check the list against the exact
  phrase before more of it is built.
- **The claim–evidence audit is the cheapest spend.** Every number in the submitted
  PDF traced to the README line that produced it, before writing anything new —
  cheaper now than being quoted back by a reviewer.

## Reframing a necessity claim

When a counterexample kills a claim ("X is necessary"), neither defend it nor drop
it silently. Convert it into a two-property claim that names the counterexample as
a boundary case; the paper then predicts what v1 only asserted. That is the
difference between a patched resubmission and one that reads as a step forward,
and it changes the title, so it is the advisor's call.

## Pitfalls

- **"Add more environments" is the comfortable answer and earns the same reviews.** A scope complaint is rarely about count; it is about the claim having no test of its limits. One environment chosen because it is where the mechanism must show is worth twelve rows of the same experiment. Sort the complaint by axis before answering it — breadth of tasks, unseen visual conditions (distractors, lighting, camera), goal coverage (one fixed goal per environment), privileged state access, causality of the mechanism, an external baseline — and check each axis separately: new environments of the same kind answer only the first.
- **A factorial shows separability, not causation.** Say exactly that. A
  dose-response across cells is the strongest defensible statement; claiming more
  hands a reviewer the sentence to quote.
- **Audit captions against the rebuttal before anything else.** A seed count in a
  table caption that contradicts the number given in the response is the cheapest
  way to lose the trust the response rebuilt, and reviewers do check.
- **Ask which reading of an ambiguous item he means before pricing it.**
  "Implement the training loop" is a two-day refactor or a three-week rewrite, and
  the deadline turns on which.
- **Never invent compute numbers.** Ask for a specific GPU-hour figure split into
  a probe budget and a run budget; the probe is the easier yes and it also
  protects the schedule when the main runs overrun.
- **Deadlines are AoE.** 23:59 AoE lands on the next local morning, so a "Friday"
  deadline is really early Saturday — verify the venue page rather than trusting
  arithmetic.

## Related

- Whether the idea is already published: `related-work`, "Novelty check from an
  idea". Do that before scheduling the experiment that tests it.
- The paper's own numbers, code and open weaknesses: the vault note for the paper,
  not this skill.
- Pre-upload vetting of the final PDF: `paper-submission-review`.
