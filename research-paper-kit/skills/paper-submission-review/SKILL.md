---
name: paper-submission-review
description: "Use when vetting a draft before arXiv/venue submission."
version: 1.0.0
author: Clarisse
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [research, paper, arxiv, submission, review, preflight]
    category: research
---

# Paper Submission Review

Pre-submission review of a manuscript PDF (arXiv or conference): read it whole, cross-check prose
against tables, catch template/venue artifacts, and return a short verdict with a fix list. He is a
PhD researcher; a public arXiv PDF carries his name and a timestamp, so "ready?" is answered from
the actual file, never from the abstract.

## Answer shape (always)

1. **Verdict first** — one line: upload-ready or not, and how much work separates it from ready
   ("The paper reads finished; the PDF is not upload-ready yet. About an hour of small fixes.").
2. **Must fix before upload** — only what would be false or broken in public (wrong running
   header, dangling code statement).
3. **Small fixes** — one line each with §/Table location.
4. **The science** — a short paragraph: does the argument hold, what will a reviewer press, does
   Limitations already own it. No fake praise; name the soft spot plainly.
5. **Posting mechanics** — abstract length, endorsement, source upload, venue preprint policy
   and deadline (verify live).
6. Close with: "Send me the .tex and I'll make the edits."

Short sentences, bullets (he reads this on Telegram), no tables.

## Procedure

1. **Extract and read the whole PDF.**
   - `pdfinfo file.pdf` — page count, Producer (LaTeX vs scan), CreationDate.
   - `pdftotext -layout file.pdf out.txt`, then `read_file` in ~600-line chunks; do not stop at
     the abstract.
   - Placeholder sweep on the text: `\?\?|TODO|XXX|placeholder|\[Table`.
   - Count the abstract's characters (drop the heading, join whitespace) — arXiv caps at 1920.
2. **Look at the pages.** `pdftoppm -f N -l N -r 80 -png file.pdf prefix`, then `vision_analyze` on
   page 1 (title, running header, authors), the table pages and a figure page. Text extraction
   hides headers, table overflow and clipped figures.
3. **Numbers audit.**
   - Recompute every prose average/delta from the table it cites.
   - Check each "Table N" pointer names a table that actually reports that thing (reproducibility
     statements and captions drift in revisions).
   - Read captions against text: seeds, epochs, units, ± meaning.
4. **Claim audit.**
   - Grep for a condition/check/control named once and never reported — a dangling claim.
   - Grep repeated terms for contradictions across sections (e.g. grayscale in Method vs RGB in
     Experiments).
   - "used only for X": find every other use (goal construction, probe labels).
   - Contribution bullets: read what the cited section/ablation actually tests; a synthetic
     controlled representation is not "the learned representation".
   - Results tables the prose never discusses — a baseline winning on one environment and going
     unmentioned is worth a line.
5. **Template and venue check.**
   - ICLR style prints "Published as a conference paper at ICLR YYYY" in the running header when
     `\iclrfinalcopy` is set — a preprint must drop it or use the style's arXiv variant. A wrong
     venue/year is a must-fix, not a nit.
   - Confirm the target venue's current CFP for preprint/anonymity policy and deadlines from the
     live page (see references/arxiv-and-venue-mechanics.md).
   - Before handing back a template fix, compile a minimal doc with the official style to prove
     it: see "Verifying a template fix" in references/arxiv-and-venue-mechanics.md.
6. **Reproducibility spot-check.**
   - Are the exact goal states, success thresholds/tolerances and evaluation episode protocol
     stated? Closed-loop numbers cannot be reproduced without them.
   - Appendix recipe parameters (K, σ, projection sizes, seeds, training time).
   - Code-availability sentence must match the platform: arXiv has no supplementary slot.
7. **Write the report** in the answer shape above.

## Pitfalls

- **The header is the first thing a reader and a moderator see.** Render page 1 and read the
  running header before anything else; `\iclrfinalcopy` leaves the "Published as a conference
  paper at …" banner on every page.
- **Fixing the ICLR header for an arXiv preprint:** keep `\iclrfinalcopy` (so authors stay visible
  and the line-number ruler stays off — removing it flips to "Under review …" plus "Anonymous
  authors") and put `\lhead{}` immediately after `\maketitle`. Verified on the official
  `iclr2027_conference.sty` with tectonic: the banner is gone from page 1 and later pages, authors
  intact. The fuller alternative is the community `iclr<year>_conference_arxiv.sty` with an
  `\iclrarxivcopy` switch (adds an \ificlrarxiv branch in `\@maketitle` and the ruler guard).
- **arXiv has no supplementary material.** Any "code is in the supplementary material" sentence
  must become a repo link or an ancillary file before upload.
- **arXiv abstract limit is 1920 characters** — count it; the PDF abstract can be pasted as-is
  only if it fits.
- **Endorsement is checked at submission time, not later.** Under the 2026 arXiv policy a new
  submitter to a category/domain needs an institutional email plus ownership of an arXiv paper in
  that endorsement domain — or a personal endorsement from an established author (the advisor is
  the natural one). Flag it before upload day.
- **Never trust a remembered deadline.** Read the venue CFP page for dates and the preprint /
  anonymity rules. (ICML allows arXiv preprints, but forbids calling the work an ICML submission
  during review and requires the anonymous PDF not to refer to the arXiv version.)
- **"only" and "identical" are load-bearing words** — verify them across the rest of the paper
  before letting them stand.
- **Check which table a pointer names.** Table numbers move; reproducibility statements can cite
  the hyperparameter tables by mistake.

## Reference

- `references/arxiv-and-venue-mechanics.md` — arXiv submission mechanics and venue policy notes
  (checked Dec 2026; re-verify against live pages).
