---
name: related-work
description: "Related work snowballing and novelty collision checks."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Research, Papers, Citations, RelatedWork, OpenAlex]
    related_skills: [arxiv, pdf]
---

# Related Work by Snowballing

Keyword search is the weakest way to build a related-work section. Start from a
paper the user already trusts, then walk the citation graph: backward to its
references, forward to everything that cites it. Forward is where the papers you
would never have queried live. Google Scholar cannot be used from this machine
(see Pitfalls); OpenAlex does the same job through a free API.

## When to Use

Load this when the user asks for related work, a literature search, "what's
been done on X", a survey of an area, or asks how a draft differs from prior
work. Also when they hand over a paper and want its neighbourhood mapped. Or
when the user proposes an idea of their own and asks who has already published
it — that is the inverse direction, see "Novelty check from an idea" below.

## Quick Start

```bash
python scripts/snowball.py arxiv:2212.06817
python scripts/snowball.py doi:10.1109/ICRA.2015.7139993 --min-cites 20 --year-from 2020
python scripts/snowball.py W2626778328 --refs 60 --cites 100 \
    --venue ICRA IROS CoRL RSS NeurIPS ICML ICLR --out related.json
```

Accepts `arxiv:ID`, `doi:...`, a bare `10.` DOI, an OpenAlex `W...` id, or a
DOI/OpenAlex URL. Prints a screenable table; `--out` writes full JSON.

Filters: `--min-cites`, `--year-from`, `--year-to`, `--venue` (case-insensitive
substrings), `--refs`, `--cites`.

## The Pipeline

1. **Seed.** Ask for one or two papers the user already cites or trusts — or the
   user's own paper. A survey in the area also works. Never seed from a keyword.
2. **Snowball.** Run the script. Both directions, always: references alone miss
   the field's later work, citations alone miss the foundations.
3. **Screen.** Cut by venue, year, citation count. In robotics/ML the venues that
   matter: ICRA, IROS, CoRL, RSS, NeurIPS, ICML, ICLR, CVPR, ICCV, ECCV, AAAI,
   TPAMI, IJRR, RA-L, T-RO, Science Robotics. Keep 10-20 survivors. Dedupe
   against papers already cited in the draft.
4. **Read the survivors.** Abstract first from the `oa_pdf` field in the JSON or
   the DOI. If `web_extract` answers "DuckDuckGo (ddgs) is a search-only backend
   and cannot extract URL content", the extract backend is search-only — fall
   back to `browser_exec` (`new_tab(url)`, then `js("document.body.innerText")`)
   or `curl -sL <url> -o file` and strip the tags. Full PDF only for the two or
   three that will be discussed at length. Use the `pdf` skill for local PDFs.
5. **Write.** Group by theme, not by year. One or two sentences per paper: what
   it does, and how it differs from the user's method. Every claim traceable to
   the paper's abstract — do not paraphrase from the title.
6. **BibTeX.** Pull entries from the DOI (`https://api.crossref.org/works/<doi>`
   → `message`), or arXiv ids via the `arxiv` skill.

## Survey of an area (a map, written to the vault)

When he asks for a full survey ("research all X alternatives", "spend a few hours"), the
deliverable is a vault folder, not a chat answer.

1. One vault folder named after the area: a main map note (`<area> — the map`) plus one note
   per cluster (8–12), each ending in a References section; link the main note from `Home.md`
   under Research.
2. The main note carries: the question and the aim in his words; a table of the notes with
   one-line descriptions; a one-paragraph answer; the gap as numbered claims; "what I would
   test first"; and a line saying which claims were checked against arXiv abs pages and which
   are analysis.
3. Each cluster note: what the family is, the key works with arXiv IDs, where the
   mechanism/heuristic lives in each member, and "what this family does not give".
4. Compile the notes into one HTML (the `pdf` skill's html-to-pdf-report reference, section
   "Compiling a report from vault notes"), print with Chrome CDP, verify with pdfinfo/
   pdftotext, and send it: `hermes send -t telegram:<chat>:<thread> "caption\nMEDIA:/abs/path.pdf"`
   (filename without spaces).
5. A new branch ("add this branch to your documents") = new note + a row in the map table +
   rebuild the PDF; keep the filename and say the revision in the caption.

## Novelty check from an idea, not a seed

The inverse direction, and the one that decides claims: the user proposes an idea
("we add a monotone temporal loss") and needs to know whether it is already
published before building it. Snowballing cannot answer this — there is no seed
paper yet.

1. **Decompose the idea into its searchable claims.** Usually three: the
   mechanism (latent distance ≈ steps in time), the setting (pixel,
   goal-conditioned, reward-free), the evaluation (linear probe / held-out goal).
   One query per claim, plus one per named ancestor you suspect.
2. **Batch the queries in one `execute_code` call.** arXiv API over `urllib`,
   10-14 `search_query` strings, `time.sleep(3.2)` between, dedupe into a dict
   keyed by arXiv id. Print id + date + title only, dump full abstracts to a
   scratch JSON, then read the abstracts of the survivors. One call for the whole
   sweep, not one tool call per query.
3. **Screen by abstract, never by title.** In a popular area most hits are title
   matches from other domains; expect the relevant set to be roughly 10% of the
   raw hits. The collision is usually a paper whose title says nothing about the
   mechanism.
4. **Report the collision first, then the surviving gap.** Name the single
   closest paper, quote the clause that separates the user's work, and name the
   citation a reviewer will use against them if they skip it. "Nobody has done
   exactly our thing" is not a finding — the gap sentence has to survive a
   reviewer who knows the nearest three papers.
5. **Say when the idea is the crowded, weak version of itself.** If the plain
   form of the idea (local smoothness, temporal contrastive positives) has a
   dozen published instances and the defensible form is narrower, say so and
   narrow it. Better to learn that before the run than in review.

## Recommendations (optional, Semantic Scholar)

Neighbours the graph does not give you:

```bash
curl -s -X POST "https://api.semanticscholar.org/recommendations/v1/papers/" \
  -H "Content-Type: application/json" \
  -d '{"positivePaperIds": ["arXiv:2212.06817"], "negativePaperIds": []}'
```

Anonymous access 429s often. It is the first thing to drop when it does — the
references + citations pair already covers the field.

## Pitfalls

- **Google Scholar blocks automation.** `scholar.google.com` returns
  "Our systems have detected unusual traffic" for shared/campus IPs. One
  attempt, then move on; Scholar has no API and retrying only burns turns. Say
  Scholar was blocked, do not silently substitute.
- **OpenAlex anonymous budget is per IP, shared by everyone on campus.** The
  error text mentions retry seconds; honour them. A free key at
  https://openalex.org/settings/api removes the shared budget — worth asking the
  user for one if a session hits limits repeatedly.
- **OpenAlex JSON can carry raw control characters** — `json.loads(..., strict=False)`,
  and curl to a file rather than printing through the shell.
- **OR filter limit is 50 ids**, `per-page` max 200. The script chunks at 40.
- **A 429 is not "no data".** Switch provider (OpenAlex ↔ Semantic Scholar) or
  wait; never report an empty result from a rate limit.
- **Never attribute a paper set to a person from a name match.** Snowballing
  finds papers, not identities; confirm authorship before saying "your work".
- OpenAlex `cited_by_count` lags by weeks and counts preprints separately from
  the published version; do not compare counts across sources in one sentence.
- **Zero keyword hits on an extracted PDF is not absence.** Confirm the
  extraction is sane before concluding a paper lacks a method: print a region you
  know is present. `pdftotext` on arXiv PDFs letter-spaces words
  ("S EMI - PARAMETRIC"), and an ar5iv page can stop after the introduction, so a
  literal search silently returns nothing on a paper that does contain the term.
  Search a short distinctive substring or a `\s*`-flexible regex, and quote the
  method section before making a claim about what a paper does.
- **"Why does nobody do X?" is a premise to check, not a why to answer.** The user's name for
  the thing may not be the field's (a "reverse world model" in the sense asked = the inverse
  dynamics model, `(s, s′) → a`). Search the standard term and its near synonyms before
  explaining an absence; if it exists, say who does it and under what name, then give the
  reason it is not the default. A confident explanation of a gap that does not exist is the
  failure.
- **A claim about what a paper does needs the paper, not the title or the memory
  of it.** When the correct attribution is uncertain, curl the PDF,
  `pdftotext` it, and read the paragraph. Getting this wrong is a false citation
  in someone's related-work section.
