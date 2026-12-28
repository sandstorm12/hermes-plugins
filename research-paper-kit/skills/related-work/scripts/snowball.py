#!/usr/bin/env python3
"""Snowball related work from one seed paper: its references and its citers.

Stdlib only. OpenAlex as the engine, Semantic Scholar optional for recs.

Seeds:
    arxiv:1706.03762
    doi:10.1109/ICRA.2015.7139993
    W2626778328            (OpenAlex work id)
    https://doi.org/...

Examples:
    python snowball.py arxiv:2212.06817
    python snowball.py doi:10.1038/s41586-021-03819-2 --min-cites 50 --year-from 2020
    python snowball.py arxiv:1706.03762 --refs 60 --cites 100 --out attn.json
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.openalex.org"
UA = "snowball/1.0 (mailto:sandstormeatwo@gmail.com)"
SELECT = "id,doi,title,publication_year,cited_by_count,authorships,primary_location,open_access,type"
CHUNK = 40


def get(url, tries=5, wait=10):
    for i in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8", "replace"), strict=False)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and i < tries - 1:
                time.sleep(wait * (i + 1))
                continue
            body = e.read().decode("utf-8", "replace")[:300]
            sys.exit(f"HTTP {e.code} from {url}\n{body}")
        except urllib.error.URLError as e:
            if i < tries - 1:
                time.sleep(wait)
                continue
            sys.exit(f"network error: {e}")
    sys.exit("gave up after retries")


def seed_url(seed):
    s = seed.strip()
    if s.startswith("http://") or s.startswith("https://"):
        return f"{BASE}/works/{s}"
    if s.startswith("W") and s[1:].isdigit():
        return f"{BASE}/works/{s}"
    if s.startswith("arxiv:"):
        return f"{BASE}/works/https://doi.org/10.48550/arXiv.{s.split(':', 1)[1].strip()}"
    if s.startswith("doi:"):
        return f"{BASE}/works/https://doi.org/{s.split(':', 1)[1].strip()}"
    if s.startswith("10."):
        return f"{BASE}/works/https://doi.org/{s}"
    sys.exit(f"unrecognised seed: {seed}")


def brief(w):
    src = ((w.get("primary_location") or {}).get("source") or {}) or {}
    auth = [a["author"]["display_name"] for a in w.get("authorships", [])[:3]]
    return {
        "id": w.get("id", "").rsplit("/", 1)[-1],
        "title": w.get("title"),
        "year": w.get("publication_year"),
        "venue": src.get("display_name"),
        "cites": w.get("cited_by_count"),
        "doi": (w.get("doi") or "").replace("https://doi.org/", ""),
        "authors": auth,
        "oa_pdf": (w.get("open_access") or {}).get("oa_url"),
    }


def fetch_refs(seed, want):
    ids = [r.rsplit("/", 1)[-1] for r in seed.get("referenced_works", [])]
    out = []
    for i in range(0, len(ids), CHUNK):
        chunk = ids[i:i + CHUNK]
        url = (f"{BASE}/works?filter=openalex:{'|'.join(chunk)}"
               f"&per-page={len(chunk)}&select={SELECT}")
        out += [brief(w) for w in get(url).get("results", [])]
        time.sleep(0.3)
    out.sort(key=lambda x: x["cites"] or 0, reverse=True)
    return out[:want]


def fetch_cites(seed, want):
    wid = seed["id"].rsplit("/", 1)[-1]
    url = (f"{BASE}/works?filter=cites:{wid}&sort=cited_by_count:desc"
           f"&per-page={min(want, 200)}&select={SELECT}")
    return [brief(w) for w in get(url).get("results", [])]


def screen(rows, a):
    out = []
    for r in rows:
        if a.min_cites and (r["cites"] or 0) < a.min_cites:
            continue
        if a.year_from and (r["year"] or 0) < a.year_from:
            continue
        if a.year_to and (r["year"] or 9999) > a.year_to:
            continue
        if a.venue and not any(v.lower() in (r["venue"] or "").lower() for v in a.venue):
            continue
        out.append(r)
    return out


def print_table(label, rows):
    print(f"\n{label} ({len(rows)})")
    for i, r in enumerate(rows, 1):
        who = ", ".join(r["authors"]) or "-"
        print(f"{i:>3}. {r['year']} | cites {r['cites']:>5} | {r['title']}")
        print(f"     {who} | {r['venue'] or '-'} | {r['doi'] or r['id']}")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("seed", help="arxiv:ID | doi:... | W-id | https URL")
    p.add_argument("--refs", type=int, default=40, help="max references to keep")
    p.add_argument("--cites", type=int, default=80, help="max citing papers to pull")
    p.add_argument("--min-cites", type=int, default=0)
    p.add_argument("--year-from", type=int, default=0)
    p.add_argument("--year-to", type=int, default=0)
    p.add_argument("--venue", nargs="*", default=[], help="venue substrings to keep")
    p.add_argument("--out", help="write full JSON here")
    a = p.parse_args()

    seed = get(f"{seed_url(a.seed)}?select=id,doi,title,publication_year,referenced_works")
    if not seed.get("id"):
        sys.exit("seed not found")
    print(f"seed: {seed['title']} ({seed.get('publication_year')}) "
          f"{seed.get('doi') or seed['id']} | {len(seed.get('referenced_works', []))} references on record")

    refs = screen(fetch_refs(seed, a.refs * 3), a)[:a.refs]
    cites = screen(fetch_cites(seed, a.cites * 3), a)[:a.cites]

    print_table("REFERENCES", refs)
    print_table("CITING PAPERS", cites)

    if a.out:
        with open(a.out, "w") as f:
            json.dump({"seed": {"title": seed.get("title"), "doi": seed.get("doi")},
                       "references": refs, "citations": cites}, f, indent=2)
        print(f"\nwrote {a.out}")


if __name__ == "__main__":
    main()
