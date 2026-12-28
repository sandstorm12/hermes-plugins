# arXiv & venue submission mechanics

Checked December 2026 against arXiv help and the ICML 2027 CFP. Re-read the live pages before each
submission; policies and dates change.

## arXiv

- Abstract field: 1920 characters max. Count before promising the abstract is paste-ready.
- Submit the LaTeX source (.tex + .bbl + .sty + figures, zipped) — arXiv compiles the PDF and the
  submission form carries title/authors; a PDF-only upload loses that. The PDF's own metadata
  title can be empty and is not a readiness issue.
- No supplementary material. Code goes in a repo link or as arXiv ancillary files; a "supplementary
  material" sentence in the paper is wrong on arXiv.
- Endorsement (updated Jan 2026): a new submitter to a category/domain needs either (1) an
  institutional email plus claimed ownership of an arXiv paper in that endorsement domain, or
  (2) a personal endorsement from an established arXiv author in the domain. The advisor is the
  natural endorser; arXiv staff cannot waive endorsement.
- Categories: cs.LG primary for learning papers, cross-list cs.RO or cs.AI as fits. Comments
  field: page count and/or code link. License: his choice.
- All co-authors must approve; confirm author order and acknowledgment wording before upload.

## ICML 2027 (live CFP and Author Instructions, Dec 2026)

- Preprints allowed: "Authors are allowed to post versions of their work on preprint servers such
  as arXiv."
- Do not advertise the work as an ICML submission during the review period (talks/social media
  included).
- The anonymized submission must not refer to the non-anonymized arXiv version; no non-anonymous
  repository links in the submission; cite own prior work in the third person.
- No dual submission to another conference/journal during review.
- Deadlines (AoE): abstract Jan 14, 2027; full paper Jan 22, 2027; site opens Jan 8; suggested
  OpenReview account creation by Dec 31, 2026.
- Format: 8-page main body max, unlimited references/appendices; AI Disclosure Statement in an
  unnumbered section before References; anonymized supplementary code.

## Per-venue checklist

- Preprint policy, anonymity conditions, deadlines — from the live CFP / Author Instructions.
- Template header: camera-ready-only banners vs preprint.
- Page limit / appendix allowance / required statements (AI disclosure, reproducibility, impact).

## Verifying a template fix (no local TeX)

The host has no `pdflatex`; a static tectonic binary compiles the official kit in seconds and
fetches missing TeX packages on demand. Both the binary and those package downloads are network
downloads: **ask the user first** and only then download. Use the pinned version below, not a
"latest" link.

1. Unzip the year's official style kit (linked from the venue's Author Guidelines; ICLR 2027:
   `https://media.iclr.cc/Conferences/ICLR2027/iclr-2027-style-files.zip`) — ask before
   downloading it too.
2. Get tectonic **0.17.0**: the `tectonic-0.17.0-x86_64-unknown-linux-musl.tar.gz` asset from the
   `tectonic@0.17.0` release of tectonic-typesetting/tectonic
   (`sha256 8533d07f9ccbd7a65824b9e0459041bca34af1eb33daba48f59215593753a3b7` — verify it),
   `tar xzf`, `./tectonic --version`.
3. Minimal doc beside the `.sty`: `\documentclass{article}`,
   `\usepackage{iclr2027_conference,times}`, the real `\title` and `\author`,
   `\iclrfinalcopy`, `\begin{document}`, `\maketitle`, the fix (`\lhead{}`), a short body and
   a `\newpage`. Compile: `./tectonic -X compile test.tex` (the first compile downloads the TeX
   packages it needs — confirm the user agreed to that).
4. `pdftotext test.pdf - | grep -nE 'Published|ICLR|Under review|Anonymous'` must print nothing,
   with author names and page numbers still present. Check page 1 as well as page 2 — the
   page-1 header is set by `\maketitle`, so a fix applied after that page ships leaves the
   banner behind.
