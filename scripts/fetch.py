"""Gather candidate papers for an issue.

Sources: arXiv API (configured categories, submission window), Hugging Face
Daily Papers (community upvotes), OpenAlex (new papers from the profile's
`venues:`, plus labs/venue/citations for the shortlist), Semantic Scholar
(author h-index, citations, venue; best effort). Drops papers already featured
(data/seen.json), pre-filters by the keyword profile, and writes:

  data/candidates/<date>.json   full records
  data/candidates/<date>.txt    compact listing for Claude to read and rank, split into
                                <date>.part2.txt, part3... when it is long

Usage: python scripts/fetch.py [--date YYYY-MM-DD] [--lookback N] [--max N] [--no-s2] [--no-openalex]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET

import metadata
from common import (ARXIV_ID_RE, CANDIDATES, SEEN, STATE, TEMPLATE_MARK, UNFILLED_PROFILE, http_get,
                    keyword_pattern, load_profile,
                    read_json, strip_version, utf8_stdout, write_json, WEIGHTS)

ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom",
        "os": "http://a9.com/-/spec/opensearch/1.1/"}
GITHUB_RE = re.compile(r"https?://github\.com/[\w.\-]+/[\w.\-]+", re.I)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- arXiv

def fetch_arxiv(categories: list[str], start: dt.date, end: dt.date) -> list[dict]:
    cats = " OR ".join(f"cat:{c}" for c in categories)
    window = f"[{start:%Y%m%d}0000 TO {end:%Y%m%d}2359]"
    query = f"({cats}) AND submittedDate:{window}"
    out, offset, page, total = [], 0, 1000, None
    while total is None or offset < total:
        params = urllib.parse.urlencode({
            "search_query": query, "sortBy": "submittedDate", "sortOrder": "descending",
            "start": offset, "max_results": page})
        _, body = http_get(f"https://export.arxiv.org/api/query?{params}", timeout=120,
                           retries=5, rate_limit_wait=20)
        root = ET.fromstring(body)
        if total is None:
            total = int(root.findtext("os:totalResults", "0", ATOM))
            log(f"arXiv: {total} papers submitted {start}..{end}")
        entries = root.findall("a:entry", ATOM)
        if not entries:
            break
        for e in entries:
            out.append(parse_entry(e))
        offset += len(entries)
        if offset < total:
            time.sleep(3.1)  # arXiv API etiquette: one request every 3 seconds
        if offset >= 10000:
            log("arXiv: stopping at 10000 results")
            break
    return out


def parse_entry(e) -> dict:
    full_id = e.findtext("a:id", "", ATOM).rsplit("/abs/", 1)[-1]
    aid = strip_version(full_id)
    text = lambda tag: re.sub(r"\s+", " ", e.findtext(tag, "", ATOM) or "").strip()
    abstract = text("a:summary")
    comment = text("arxiv:comment")
    cats = [c.get("term") for c in e.findall("a:category", ATOM)]
    prim = e.find("arxiv:primary_category", ATOM)
    return {
        "id": aid,
        "version": full_id[len(aid):] or "v1",
        "title": text("a:title"),
        "abstract": abstract,
        "authors": [a.findtext("a:name", "", ATOM) for a in e.findall("a:author", ATOM)],
        "categories": cats,
        "primary_category": prim.get("term") if prim is not None else (cats[0] if cats else ""),
        "published": text("a:published")[:10],
        "comment": comment,
        "code_urls": sorted(set(GITHUB_RE.findall(abstract + " " + comment))),
        "sources": ["arxiv"],
    }


def fetch_arxiv_ids(ids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        params = urllib.parse.urlencode({"id_list": ",".join(chunk), "max_results": len(chunk)})
        _, body = http_get(f"https://export.arxiv.org/api/query?{params}", timeout=120,
                           retries=5, rate_limit_wait=20)
        out += [parse_entry(e) for e in ET.fromstring(body).findall("a:entry", ATOM)]
        time.sleep(3.1)
    return out


# ---------------------------------------------------------------- Hugging Face

def fetch_hf(start: dt.date, end: dt.date) -> dict[str, dict]:
    """arXiv id -> HF signals, across each day in the window."""
    out: dict[str, dict] = {}
    d = start
    while d <= end:
        try:
            _, body = http_get(f"https://huggingface.co/api/daily_papers?date={d}", timeout=30)
            for item in json.loads(body):
                p = item.get("paper", {})
                aid = p.get("id", "")
                if not re.match(r"^\d{4}\.\d{4,5}$", aid):
                    continue
                org = (item.get("organization") or p.get("organization") or {})
                prev = out.get(aid, {})
                out[aid] = {
                    "upvotes": max(p.get("upvotes", 0), prev.get("upvotes", 0)),
                    "org": org.get("fullname") or org.get("name") or "",
                    "github": p.get("githubRepo") or "",
                    "github_stars": p.get("githubStars") or 0,
                    "project_page": p.get("projectPage") or "",
                    "comments": item.get("numComments", 0),
                    "title": p.get("title", ""),
                    "abstract": re.sub(r"\s+", " ", p.get("summary", "")).strip(),
                    "authors": [a.get("name", "") for a in p.get("authors", [])],
                    "published": (p.get("publishedAt") or "")[:10],
                }
        except Exception as ex:  # HF is a bonus signal; never fail the run on it
            log(f"HF daily papers {d}: {ex}")
        d += dt.timedelta(days=1)
    log(f"Hugging Face: {len(out)} papers in window")
    return out


# ---------------------------------------------------------------- Semantic Scholar

def s2_key(c: dict) -> str:
    if ARXIV_ID_RE.match(c["id"]):
        return f"ARXIV:{c['id']}"
    doi = (c.get("openalex") or {}).get("doi", "")
    return "DOI:" + doi.split("doi.org/", 1)[-1] if doi else ""


def enrich_s2(cands: list[dict]) -> None:
    cands = [c for c in cands if s2_key(c)]
    ids = [s2_key(c) for c in cands]
    if not ids:
        return
    url = ("https://api.semanticscholar.org/graph/v1/paper/batch?"
           "fields=citationCount,influentialCitationCount,venue,journal,authors.name,authors.hIndex")
    headers = {"Content-Type": "application/json"}
    if os.environ.get("S2_API_KEY"):  # free key: semanticscholar.org/product/api
        headers["x-api-key"] = os.environ["S2_API_KEY"]
    try:
        _, body = http_get(url, data=json.dumps({"ids": ids}).encode(),
                           headers=headers, timeout=60, retries=2)
    except Exception as ex:
        log(f"Semantic Scholar: skipped ({ex})")
        return
    hits = 0
    for c, rec in zip(cands, json.loads(body)):
        if not rec:
            continue
        hits += 1
        hs = [a.get("hIndex") or 0 for a in rec.get("authors", [])]
        c["s2"] = {"citations": rec.get("citationCount", 0),
                   "influential_citations": rec.get("influentialCitationCount", 0),
                   "max_author_hindex": max(hs) if hs else 0,
                   "venue": rec.get("venue") or (rec.get("journal") or {}).get("name") or ""}
    log(f"Semantic Scholar: matched {hits}/{len(cands)}")


# ---------------------------------------------------------------- scoring

def prefilter(cands: list[dict], profile: dict, cap: int, hf_min: int) -> list[dict]:
    topics = [(t, WEIGHTS.get(t["weight"], 2), [keyword_pattern(k) for k in t["keywords"]])
              for t in profile["topics"]]
    excl = [keyword_pattern(k) for k in profile["exclude"]]
    authors = {a.lower() for a in profile["authors"]}
    labs = [keyword_pattern(l) for l in profile["labs"]]

    for c in cands:
        title, abstract = c["title"], c["abstract"]
        score, matched = 0.0, []
        for t, w, pats in topics:
            in_title = any(p.search(title) for p in pats)
            in_abs = sum(1 for p in pats if p.search(abstract))
            if in_title or in_abs:
                matched.append(t["name"])
                score += w * (2 * in_title + min(in_abs, 3) * 0.5)
        if any(p.search(title) for p in excl):
            score -= 6
        hits = [a for a in c["authors"] if a.lower() in authors]
        if hits:
            score += 3
            c["watchlist_authors"] = hits
        oa = c.get("openalex") or {}
        org = " | ".join([c.get("hf", {}).get("org", "")] +
                         [n for l in oa.get("labs", []) for n in [l["name"], *l.get("acronyms", [])]])
        lab_hits = [p.pattern for p in labs if p.search(org) or p.search(abstract)]
        if lab_hits:
            score += 1.5
        if oa.get("venue") and matched:  # on-topic and peer reviewed
            score += 1.0
        up = c.get("hf", {}).get("upvotes", 0)
        score += min(5.0, math.log2(1 + up)) if up else 0
        if c["code_urls"] or c.get("hf", {}).get("github"):
            score += 0.5
        c["prefilter_score"] = round(score, 2)
        c["matched_topics"] = matched

    ranked = sorted(cands, key=lambda c: -c["prefilter_score"])
    # Per-topic quota first, so one busy topic can't crowd out the others.
    chosen: dict[str, dict] = {}
    quota = max(2, cap // max(1, 2 * len(topics)))
    for t, _, _ in topics:
        for c in [c for c in ranked if t["name"] in c["matched_topics"]][:quota]:
            chosen[c["id"]] = c
    for c in ranked:  # strongly upvoted papers always get a look
        if c.get("hf", {}).get("upvotes", 0) >= hf_min and c["prefilter_score"] > 0:
            chosen[c["id"]] = c
    # So do on-topic papers from the watched venues, which arXiv's volume would otherwise drown out.
    venue_hits = [c for c in ranked if (c.get("openalex") or {}).get("venue")
                  and c["matched_topics"] and c["prefilter_score"] >= 5]
    for c in venue_hits[:max(3, cap // 6)]:
        chosen[c["id"]] = c
    for c in ranked:
        if len(chosen) >= cap:
            break
        if c["prefilter_score"] > 0:
            chosen[c["id"]] = c
    return sorted(chosen.values(), key=lambda c: -c["prefilter_score"])


# ---------------------------------------------------------------- output

def links(c: dict) -> dict:
    aid = c["id"]
    oa = c.get("openalex") or {}
    if ARXIV_ID_RE.match(aid):
        l = {"abs": f"https://arxiv.org/abs/{aid}", "pdf": f"https://arxiv.org/pdf/{aid}",
             "html": f"https://arxiv.org/html/{aid}"}
    else:
        l = {"pdf": oa["oa_url"]} if oa.get("oa_url", "").lower().endswith(".pdf") else {}
    doi = oa.get("doi") or ""
    if "10.48550/arxiv" in doi.lower():  # arXiv's own DOI is not a published version
        doi = ""
    venue_url = oa.get("venue", {}).get("url") or doi
    if venue_url:
        l["landing"] = venue_url
    if c.get("hf"):
        l["hf"] = f"https://huggingface.co/papers/{aid}"
    code = c.get("hf", {}).get("github") or (c["code_urls"][0] if c["code_urls"] else "")
    if code:
        l["code"] = code
    if c.get("hf", {}).get("project_page"):
        l["project"] = c["hf"]["project_page"]
    return l


# Claude Code's Read tool refuses files over 256 KB or 50k tokens, so a long listing
# (a raised max_candidates_for_review) is written in parts that each fit in one Read.
PART_CHARS = 90_000


def write_listing(path, date: str, cands: list[dict], window: str) -> list:
    entries = []
    for i, c in enumerate(cands, 1):
        lines = []
        sig = [f"prefilter {c['prefilter_score']}"]
        hf = c.get("hf", {})
        if hf:
            sig.append(f"HF upvotes {hf.get('upvotes', 0)}")
            if hf.get("org"):
                sig.append(f"org {hf['org']}")
        if c.get("s2"):
            s2 = c["s2"]
            sig.append(f"max author h-index {s2['max_author_hindex']}, cites {s2['citations']}")
        oa = c.get("openalex") or {}
        venue = oa.get("venue", {}).get("name") or (c.get("s2") or {}).get("venue")
        if venue:
            sig.append(f"venue {venue}")
        if c.get("watchlist_authors"):
            sig.append("watchlist: " + ", ".join(c["watchlist_authors"]))
        if c["links"].get("code"):
            sig.append("code: " + c["links"]["code"])
        authors = ", ".join(c["authors"][:6]) + (" et al." if len(c["authors"]) > 6 else "")
        abstract = c["abstract"] if len(c["abstract"]) <= 1100 else c["abstract"][:1100] + "…"
        labs = "; ".join(l["name"] for l in oa.get("labs", []))
        if not ARXIV_ID_RE.match(c["id"]):
            src = ("open access: " + oa["oa_url"]) if oa.get("open_access") and oa.get("oa_url") \
                else "not open access, abstract only"
            sig.append(f"not on arXiv ({src})")
        lines += [f"[{i}] {c['id']}  {c['title']}",
                  f"    {authors}",
                  (f"    labs: {labs}" if labs else None),
                  f"    {c['primary_category']} | {c['published']} | topics: {', '.join(c['matched_topics']) or '-'}",
                  f"    signals: {'; '.join(sig)}",
                  (f"    comment: {c['comment']}" if c.get("comment") else None),
                  f"    {abstract}", ""]
        entries.append("\n".join(l for l in lines if l is not None))
    parts, cur, size = [], [], 0
    for e in entries:
        if cur and size + len(e) > PART_CHARS:
            parts.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += len(e) + 1
    parts.append(cur)
    for old in path.parent.glob(f"{date}.part*.txt"):
        old.unlink()
    paths = [path] + [path.with_name(f"{date}.part{n}.txt") for n in range(2, len(parts) + 1)]
    for n, (p, chunk) in enumerate(zip(paths, parts), 1):
        head = [f"# Candidates for {date}  ({len(cands)} papers, window {window})"
                + (f"  — part {n} of {len(parts)}" if len(parts) > 1 else ""),
                "# Sorted by keyword pre-filter score. Judge on substance, not on this score."]
        if n < len(parts):
            head.append(f"# Continued in {paths[n].name}: read every part before ranking.")
        p.write_text("\n".join(head) + "\n\n" + "\n".join(chunk), encoding="utf-8")
    return paths


def main() -> None:
    utf8_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--lookback", type=int)
    ap.add_argument("--max", type=int)
    ap.add_argument("--no-s2", action="store_true")
    ap.add_argument("--no-openalex", action="store_true")
    args = ap.parse_args()

    profile = load_profile()
    if TEMPLATE_MARK in profile["raw"]:
        raise SystemExit(UNFILLED_PROFILE)
    cfg = profile["config"]
    end = dt.date.fromisoformat(args.date)
    lookback = args.lookback or cfg["lookback_days"]
    state = read_json(STATE, {})
    if state.get("last_issue") and not args.lookback:
        gap = (end - dt.date.fromisoformat(state["last_issue"])).days + 1
        lookback = min(max(lookback, gap), 10)  # catch up after skipped days
    start = end - dt.timedelta(days=lookback)
    cap = args.max or cfg["max_candidates_for_review"]

    seen = read_json(SEEN, {})
    took: dict[str, float] = {}

    def step(name, fn, *a):
        t0 = time.monotonic()
        log(f"[fetch] {name}…")
        try:
            return fn(*a)
        finally:
            took[name] = round(time.monotonic() - t0, 1)
            log(f"[fetch] {name} done in {took[name]:.0f}s")

    arxiv = step("arXiv listing", fetch_arxiv, cfg["arxiv_categories"], start, end)
    by_id = {c["id"]: c for c in arxiv}
    # Hugging Face Daily Papers is machine-learning only: skip it for profiles in other fields.
    ml = any(c.startswith(("cs.", "eess.")) or c == "stat.ML" for c in cfg["arxiv_categories"])
    hf = step("Hugging Face daily papers", fetch_hf, start, end) if ml else {}
    missing = [i for i in hf if i not in by_id]
    if missing:  # trending HF papers outside our categories/window: get arXiv metadata
        try:
            for c in step("arXiv lookup of HF papers", fetch_arxiv_ids, missing):
                by_id[c["id"]] = c
        except Exception as ex:
            log(f"arXiv id lookup failed ({ex}); using HF metadata")
            for i in missing:
                h = hf[i]
                by_id[i] = {"id": i, "version": "", "title": h["title"], "abstract": h["abstract"],
                            "authors": h["authors"], "categories": [], "primary_category": "",
                            "published": h["published"], "comment": "", "code_urls": [],
                            "sources": []}
    for i, h in hf.items():
        if i in by_id:
            by_id[i]["hf"] = {k: h[k] for k in ("upvotes", "org", "github", "github_stars",
                                                 "project_page", "comments")}
            by_id[i]["sources"] = sorted(set(by_id[i]["sources"]) | {"huggingface"})

    venue_papers = []
    if profile["venues"] and not args.no_openalex:
        try:
            venue_papers = step("OpenAlex venues", metadata.fetch_venues, profile["venues"], start, end)
        except Exception as ex:  # a bonus source; never fail the run on it
            log(f"OpenAlex venues: skipped ({ex})")
    for v in venue_papers:
        if v["id"] in by_id:  # the arXiv preprint of a journal/conference paper
            by_id[v["id"]]["openalex"] = v["openalex"]
            by_id[v["id"]]["sources"] = sorted(set(by_id[v["id"]]["sources"]) | {"openalex"})
        else:
            by_id[v["id"]] = v

    pool = [c for c in by_id.values() if c["id"] not in seen]
    log(f"Pool: {len(by_id)} unique, {len(by_id) - len(pool)} already featured")
    cands = prefilter(pool, profile, cap * 3, cfg["hf_min_upvotes"])
    if not args.no_openalex:
        try:  # labs and venues for the shortlist, then rank again with them
            hits = step("OpenAlex labs and venues", metadata.enrich, cands)
            log(f"OpenAlex: matched {hits}/{len(cands)}")
        except Exception as ex:
            log(f"OpenAlex enrichment: skipped ({ex})")
    cands = prefilter(cands, profile, cap, cfg["hf_min_upvotes"])
    if not args.no_s2:
        step("Semantic Scholar", enrich_s2, cands)
    for c in cands:
        c["links"] = links(c)

    window = f"{start}..{end}"
    write_json(CANDIDATES / f"{args.date}.json",
               {"date": args.date, "window": window, "pool_size": len(pool), "candidates": cands})
    listing = write_listing(CANDIDATES / f"{args.date}.txt", args.date, cands, window)
    by_topic: dict[str, int] = {}
    for c in cands:
        for t in c["matched_topics"]:
            by_topic[t] = by_topic.get(t, 0) + 1
    print(json.dumps({"date": args.date, "window": window, "arxiv": len(arxiv), "hf": len(hf),
                      "openalex_venues": len(venue_papers),
                      "pool": len(pool), "candidates": len(cands), "by_topic": by_topic,
                      "seconds": took,
                      "listing": [str(p) for p in listing]}, indent=1))


if __name__ == "__main__":
    main()
