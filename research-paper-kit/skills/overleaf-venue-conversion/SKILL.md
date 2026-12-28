---
name: overleaf-venue-conversion
description: Use when converting a paper to another venue format.
version: 1.0.0
author: Clarisse
license: MIT
metadata:
  hermes:
    tags: [latex, overleaf, icml, iclr, paper]
    related_skills: [paper-submission-review, paper-revision-planning]
---

# Overleaf venue conversion (ICLR <-> ICML)

## When to Use
The user asks for a copy of a paper in another venue's format (e.g. "convert it to the ICML 2027 version"), or a converted build has layout/spacing complaints.

When asked for a copy of a paper in another venue's format: make a NEW Overleaf project; leave the original untouched and pushed.

## Access
- Clone with the Overleaf git bridge: `https://git.overleaf.com/<project-id>`.
- Never put the Overleaf token in `.git/config`: use a git credential helper (mode 700) that reads the token from a private file.
- Make the new project in the Overleaf UI (duplicate the original there in a signed-in browser), then `git clone` the new project id.
- The git bridge cannot rename a project (the title is not in the repo) — renaming is Overleaf UI only.

## Conversion pitfalls (ICLR single-column -> ICML two-column)
- `\usepackage{icml2027}` (ICML 2028 template may not exist yet — say so instead of guessing).
- Long title: `\icmltitlerunning{Short Title}` or the header reads "Title Suppressed Due to Excessive Size".
- ICML's `algorithmic.sty` already defines `\algorithmicrequire` etc.: drop `\usepackage{algpseudocode}`, rewrite bodies with `\STATE \FOR \ENDFOR \COMMENT`; drop `\theHalgorithm` if it errors "already defined".
- Single-column `\textwidth` floats -> `figure*`/`table*`; wide tabulars -> `tabularx{\textwidth}{...}`; split overfull display equations with `aligned` + `\qquad`.
- Do NOT make every table full width: small 3-column tables -> `tabularx{\columnwidth}{Xcc}`. Too many `table*`/`figure*` floats pile up into float-only pages and half-empty columns.
- Weird spacing = `\flushbottom` (set by the class) stretching column glue when a display cannot fit (big gaps around equations; `Underfull \vbox (badness 10000) while \output is active`). Fix: `\raggedbottom` right after `\begin{document}`.
- Default icml2027 is blind mode (line numbers, Anonymous); `\usepackage[accepted]{icml2027}` for camera-ready.

## Verify (real pdfLaTeX, not tectonic)
- Build in a scratch dir with a pinned TeX Live image, `texlive/texlive:TL2025-historic` (not `:latest`, whose content changes): `docker run --rm -v ...:/work -w /work texlive/texlive:TL2025-historic`, pdflatex -> bibtex -> pdflatex x2. Tectonic hides errors (e.g. `\theHalgorithm`). Ask the user before pulling the image — a multi-GB download.
- Gates: `grep -c '^!' = 0`; `grep -c Overfull = 0`; `pdfinfo` Pages; `pdftotext -layout` to see the References page vs the page limit.
- Fill check: `pdftotext -bbox` -> parse per-page word boxes; per column take max yMax of body words excluding pure-digit words (line-number ruler, page number); full column ~717–721 pt, much lower = float pile or short column.
- Render with `pdftoppm -png -r 100` and LOOK at the pages (vision) — the log alone misses stretched gaps.
- Commit and push to Overleaf `main`; report what changed.
