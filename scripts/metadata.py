"""OpenAlex metadata: papers from top venues, institutions ("labs") and venues for papers.

Used by fetch.py (venue feed, enrichment), paper.py (non-arXiv papers) and render.py
(turning a lab name into a link). All calls are best effort: callers catch failures.
"""
from __future__ import annotations

import re

from common import (INSTITUTIONS, VENUE_SOURCES, clean_institution, log, openalex, read_json,
                    short_oa_id, write_json)

ARXIV_IN_URL = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", re.I)
ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", re.I)
GITHUB_RE = re.compile(r"https?://github\.com/[\w.\-]+/[\w.\-]+", re.I)
PHYSICAL_SCIENCES = "3"  # OpenAlex domain: CS, engineering, physics, maths (no bio/health)
PEER_REVIEWED = ("journal", "conference")
WORK_FIELDS = ("id,doi,title,publication_date,authorships,primary_location,locations,"
               "abstract_inverted_index,open_access,best_oa_location,cited_by_count,type")


# ---------------------------------------------------------------- parsing works

def abstract_text(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = sorted((i, w) for w, idx in inv.items() for i in idx)
    return re.sub(r"\s+", " ", " ".join(w for _, w in pos)).strip()


def arxiv_id_of(work: dict) -> str:
    m = ARXIV_DOI.search(work.get("doi") or "")
    if m:
        return m.group(1)
    for loc in work.get("locations") or []:
        for k in ("landing_page_url", "pdf_url"):
            m = ARXIV_IN_URL.search(loc.get(k) or "")
            if m:
                return m.group(1)
    return ""


def venue_of(work: dict) -> dict:
    """The peer-reviewed venue a work appeared in, if any (not arXiv or another repository)."""
    locs = [work.get("primary_location") or {}] + list(work.get("locations") or [])
    for loc in locs:
        src = loc.get("source") or {}
        if src.get("type") in PEER_REVIEWED or (src.get("display_name") or "").lower() == "techrxiv":
            return {"name": src.get("display_name", ""), "type": src.get("type", ""),
                    "url": loc.get("landing_page_url") or work.get("doi") or ""}
    return {}


def labs_of(work: dict, top: int = 3) -> list[dict]:
    """The 1-3 institutions most of the authors come from. Each author counts once per
    institution; the first author adds 0.5 and the last author (usually the PI) adds 1.
    A sub-unit is folded into its parent when the parent is also on the paper
    (Tsinghua SIGS -> Tsinghua University), except under a company (Google DeepMind stays)."""
    auths = work.get("authorships") or []
    info: dict[str, dict] = {}
    for a in auths:
        for inst in a.get("institutions") or []:
            k = short_oa_id(inst.get("id", ""))
            if k:
                info[k] = {"name": clean_institution(inst.get("display_name", ""), inst.get("type") or ""),
                           "id": k, "type": inst.get("type") or "", "country": inst.get("country_code") or "",
                           "lineage": [short_oa_id(x) for x in inst.get("lineage") or [] if short_oa_id(x) != k]}
    parent = {}
    for k, i in info.items():
        ups = [u for u in i["lineage"] if u in info and info[u]["type"] != "company"]
        parent[k] = ups[-1] if ups else k
    use_raw = not info  # OpenAlex has only the raw strings for some very new papers
    score: dict[str, float] = {}
    count: dict[str, int] = {}
    for n, a in enumerate(auths):
        bonus = (0.5 if n == 0 else 0) + (1 if n == len(auths) - 1 and n > 0 else 0)
        keys = {info[parent[short_oa_id(i.get("id", ""))]]["name"]
                for i in a.get("institutions") or [] if short_oa_id(i.get("id", "")) in info}
        if use_raw:
            keys = {r.strip(" ,;") for r in a.get("raw_affiliation_strings") or []
                    if 3 <= len(r.strip()) <= 60 and (len(r.split()) >= 2 or r.strip().isupper())
                    and not re.search(r"(?i)equal|corresponding|independent|\bis with\b|@", r)}
        for k in keys:
            score[k] = score.get(k, 0) + 1 + bonus
            count[k] = count.get(k, 0) + 1
    by_name = {}
    for k, i in info.items():
        if parent[k] == k:
            by_name.setdefault(i["name"], i)
    out = []
    for name in sorted(score, key=lambda k: -score[k])[:top]:
        i = by_name.get(name, {"id": "", "type": "", "country": ""})
        out.append({"name": name, "id": i["id"], "type": i["type"], "country": i["country"],
                    "authors": count[name]})
    return out


def work_to_candidate(w: dict) -> dict:
    """A candidate record (same shape fetch.py builds from arXiv) for a work found in OpenAlex."""
    aid = arxiv_id_of(w)
    abstract = abstract_text(w.get("abstract_inverted_index"))
    venue = venue_of(w)
    return {
        "id": aid or short_oa_id(w["id"]),
        "version": "",
        "title": re.sub(r"\s+", " ", w.get("title") or "").strip(),
        "abstract": abstract,
        "authors": [(a.get("author") or {}).get("display_name", "") for a in w.get("authorships") or []],
        "categories": [],
        "primary_category": venue.get("name", ""),
        "published": w.get("publication_date") or "",
        "comment": "",
        "code_urls": sorted(set(GITHUB_RE.findall(abstract))),
        "sources": ["openalex"],
        "openalex": openalex_signals(w),
    }


def openalex_signals(w: dict) -> dict:
    oa = w.get("open_access") or {}
    best = w.get("best_oa_location") or {}
    return {"id": short_oa_id(w.get("id", "")), "doi": w.get("doi") or "",
            "citations": w.get("cited_by_count") or 0, "venue": venue_of(w), "labs": labs_of(w),
            "open_access": bool(oa.get("is_oa")),
            "oa_url": best.get("pdf_url") or best.get("landing_page_url") or oa.get("oa_url") or ""}


# ---------------------------------------------------------------- venue feed

def resolve_venues(names: list[str]) -> dict[str, dict]:
    """profile venue name -> {id, name}, cached in data/venue_sources.json."""
    cache = read_json(VENUE_SOURCES, {})
    changed = False
    for n in names:
        if n in cache:
            continue
        try:
            res = openalex("sources", {"search": n, "per-page": 5,
                                       "select": "id,display_name,type,works_count"})["results"]
        except Exception as ex:
            log(f"OpenAlex: could not look up venue {n!r} ({ex})")
            continue
        exact = [r for r in res if r["display_name"].lower() == n.lower()]
        best = (exact or res or [None])[0]
        if not best:
            log(f"OpenAlex: no venue matches {n!r}; check the spelling in profile.md")
            continue
        cache[n] = {"id": short_oa_id(best["id"]), "name": best["display_name"]}
        changed = True
        if not exact:
            log(f"OpenAlex: venue {n!r} matched to {best['display_name']!r}")
    if changed:
        write_json(VENUE_SOURCES, cache)
    return {n: cache[n] for n in names if n in cache}


def fetch_venues(names: list[str], start, end, limit: int = 600) -> list[dict]:
    """Recent papers (CS/engineering/physics) from the profile's venues, as candidates."""
    venues = resolve_venues(names)
    if not venues:
        return []
    ids = [v["id"] for v in venues.values()]
    out, page = [], 1
    flt = (f"primary_location.source.id:{'|'.join(ids)},from_publication_date:{start},"
           f"to_publication_date:{end},has_abstract:true,primary_topic.domain.id:{PHYSICAL_SCIENCES}")
    # Numbered pages, not cursor=: OpenAlex refuses cursor paging past page 1 without an
    # API key (HTTP 401), while page=N works keyless for the first 10,000 results.
    while len(out) < limit:
        try:
            j = openalex("works", {"filter": flt, "per-page": 200, "page": page, "select": WORK_FIELDS})
        except Exception as ex:
            if not out:
                raise
            log(f"OpenAlex venues: stopped at page {page} ({ex}); keeping the {len(out)} papers already fetched")
            break
        out += [work_to_candidate(w) for w in j["results"] if w.get("title")]
        if len(j["results"]) < 200 or page * 200 >= j["meta"].get("count", 0):
            break
        page += 1
    log(f"OpenAlex venues: {len(out)} papers from {len(venues)} venues")
    return out


# ---------------------------------------------------------------- enrichment

def enrich(cands: list[dict]) -> int:
    """Add c['openalex'] (labs, venue, citations, open access) to arXiv candidates that
    lack it. Returns how many matched."""
    todo = [c for c in cands if "openalex" not in c and re.match(r"^\d{4}\.\d{4,5}$", c["id"])]
    hits = 0
    for i in range(0, len(todo), 50):
        chunk = todo[i:i + 50]
        flt = "doi:" + "|".join(f"10.48550/arxiv.{c['id']}" for c in chunk)
        j = openalex("works", {"filter": flt, "per-page": 50, "select": WORK_FIELDS})
        by_id = {arxiv_id_of(w): w for w in j["results"]}
        for c in chunk:
            w = by_id.get(c["id"])
            if w:
                c["openalex"] = openalex_signals(w)
                hits += 1
    attach_institutions(cands)
    return hits


def attach_institutions(cands: list[dict]) -> None:
    """Fill homepage url and acronyms for each candidate's labs (cached in data/institutions.json)."""
    cache = read_json(INSTITUTIONS, {})
    need = sorted({l["id"] for c in cands for l in (c.get("openalex") or {}).get("labs", [])
                   if l.get("id") and l["id"] not in cache})
    for i in range(0, len(need), 50):
        try:
            j = openalex("institutions", {"filter": "openalex:" + "|".join(need[i:i + 50]), "per-page": 50,
                                          "select": "id,display_name,homepage_url,display_name_acronyms,type"})
        except Exception as ex:
            log(f"OpenAlex institutions: skipped ({ex})")
            break
        for r in j["results"]:
            cache[short_oa_id(r["id"])] = {"name": clean_institution(r["display_name"]),
                                           "url": r.get("homepage_url") or "",
                                           "acronyms": r.get("display_name_acronyms") or []}
    if need:
        write_json(INSTITUTIONS, cache)
    for c in cands:
        for l in (c.get("openalex") or {}).get("labs", []):
            got = cache.get(l.get("id", ""), {})
            l["url"] = got.get("url") or (f"https://openalex.org/{l['id']}" if l.get("id") else "")
            l["acronyms"] = got.get("acronyms", [])


def lab_link(name: str, known: list[dict]) -> dict:
    """{name, url} for a lab name written in an issue entry: matched against the paper's
    OpenAlex labs first, then the institution cache, then OpenAlex search."""
    low = name.lower()
    for l in known:
        names = [l.get("name", "").lower()] + [a.lower() for a in l.get("acronyms", [])]
        if any(n and (n == low or n in low or low in n) for n in names):
            return {"name": name, "url": l.get("url", "")}
    cache = read_json(INSTITUTIONS, {})
    hit = cache.get("by_name", {}).get(low)
    if hit is not None:
        return {"name": name, "url": hit}
    url = ""
    try:
        res = openalex("autocomplete/institutions", {"q": name}, timeout=20, retries=1)["results"]
        if res:
            iid = short_oa_id(res[0]["id"])
            url = (cache.get(iid) or {}).get("url") or ""
            if not url:
                r = openalex(f"institutions/{iid}", {"select": "homepage_url"}, timeout=20, retries=1)
                url = r.get("homepage_url") or f"https://openalex.org/{iid}"
    except Exception as ex:
        log(f"OpenAlex: no link for lab {name!r} ({ex})")
        return {"name": name, "url": ""}
    cache.setdefault("by_name", {})[low] = url
    write_json(INSTITUTIONS, cache)
    return {"name": name, "url": url}


def work(wid: str) -> dict:
    return openalex(f"works/{wid}", {"select": WORK_FIELDS})


def lookup(pid: str) -> dict | None:
    """One paper's metadata by arXiv or OpenAlex id: {title, authors, published, signals}
    (signals as in openalex_signals, with lab homepages). None if OpenAlex doesn't have it."""
    if re.match(r"^\d{4}\.\d{4,5}$", pid):
        res = openalex("works", {"filter": f"doi:10.48550/arxiv.{pid}", "select": WORK_FIELDS})["results"]
        w = res[0] if res else None
    else:
        w = work(pid)
    if not w:
        return None
    c = {"id": pid, "openalex": openalex_signals(w)}
    attach_institutions([c])
    return {"title": re.sub(r"\s+", " ", w.get("title") or "").strip(), "published": w.get("publication_date") or "",
            "authors": [(a.get("author") or {}).get("display_name", "") for a in w.get("authorships") or []],
            "signals": c["openalex"]}
