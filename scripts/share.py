"""Share an issue as a guide, and import a friend's guide so Claude builds it for you.

  python scripts/share.py guide <key>                       print the guide for one of your issues
  python scripts/share.py import-guide <file> [--from NAME] save a friend's guide; prints its id
  python scripts/share.py show <id>                         print a saved guide for Claude to follow

A guide passes on the selection, not the text: each paper's id and title, the figures
worth showing and why, and the sharer's TL;DR, takeaways and caveats as hints. It leaves
out everything personal to the sharer ("why it matters to you", scores, ratings,
comments, replies). The importer's Claude rereads every paper and writes the issue for
the importer's own profile (`/daily-paper import <id>`).

The guide is Markdown that people can read, with the same data in a JSON comment at
the end so it reads back exactly. Saved guides go to data/imports/<id>.json. Saving
the same guide twice returns the first id.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sys
import urllib.parse
from pathlib import Path

from common import (ARXIV_ID_RE, DATA, DATE_RE, ISSUE_JSON, PAPER_ID_RE, now_iso, read_json,
                    strip_version, utf8_stdout, write_json)

IMPORTS = DATA / "imports"
FORMAT = "daily-paper-guide"
VERSION = 1
GUIDE_RE = re.compile(r"<!--\s*daily-paper-guide\s*(\{.*\})\s*-->", re.S)
GUIDE_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
FIG_ID_RE = re.compile(r"^[\w.\-]{1,40}$")
MAX_PAPERS = 20


class ShareError(ValueError):
    pass


# ---------------------------------------------------------------- building a guide

def _paper_guide(p: dict) -> dict:
    q = {"id": p["id"], "title": p.get("title", "")}
    authors = p.get("authors") or []
    q["authors"] = [authors] if isinstance(authors, str) else list(authors)
    for k in ("tldr", "caveats"):
        if p.get(k):
            q[k] = p[k]
    q["takeaways"] = list(p.get("key_results") or [])
    q["labs"] = [l["name"] for l in p.get("labs") or [] if l.get("name")]
    if (p.get("venue") or {}).get("name"):
        q["venue"] = p["venue"]["name"]
    if p["links"].get("code"):
        q["code"] = p["links"]["code"]
    q["figures"] = [{"id": f["id"] if isinstance(f, dict) else str(f),
                     "why": (f.get("note") if isinstance(f, dict) else "") or ""}
                    for f in p.get("figures") or []]
    return q


def guide_data(key: str) -> dict:
    import render
    issue, _ = render.load_issue(key)
    return {"format": FORMAT, "version": VERSION, "date": issue["date"],
            "editors_note": issue.get("editors_note", ""),
            # passing on a guide you imported keeps who picked the papers
            "shared_by": issue.get("shared_by", "") if issue.get("imported_at") else "",
            "papers": [_paper_guide(p) for p in issue["papers"]]}


def _where(pid: str) -> str:
    return f"arXiv {pid}" if ARXIV_ID_RE.match(pid) else f"OpenAlex {pid} (not on arXiv)"


def guide_md(g: dict, for_claude: bool = False) -> str:
    """The readable guide. for_claude: the version `show` prints during an import."""
    L = [f"# Daily Paper guide: {g['date']}" + (f" (papers picked by {g['shared_by']})" if g.get("shared_by") else ""), ""]
    if not for_claude:
        L += ["*A guide to rebuild this Daily Paper issue for someone else. It lists the papers, the figures "
              "worth showing and the sharer's takeaways; the receiving Daily Paper's Claude rereads each paper "
              "and writes the issue for its own reader. To build it: use the Import button on your Daily Paper, "
              "or run `/daily-paper import <this file>` in Claude Code.*", ""]
    if g.get("editors_note"):
        L += ["## The sharer's editor's note", "", g["editors_note"], ""]
    L += [f"## Papers ({len(g['papers'])})", ""]
    for i, p in enumerate(g["papers"], 1):
        L += [f"### {i}. {p.get('title') or p['id']}", "", f"- **Paper:** {_where(p['id'])}"]
        if p.get("authors"):
            a = p["authors"]
            L.append(f"- **Authors:** {', '.join(a[:6])}" + (f" and {len(a) - 6} more" if len(a) > 6 else ""))
        if p.get("labs"):
            L.append(f"- **Labs:** {', '.join(p['labs'])}")
        if p.get("venue"):
            L.append(f"- **Venue:** {p['venue']}")
        if p.get("code"):
            L.append(f"- **Code:** {p['code']}")
        if p.get("tldr"):
            L.append(f"- **Sharer's TL;DR:** {p['tldr']}")
        if p.get("takeaways"):
            L.append("- **Sharer's key takeaways** (hints: check each against the paper):")
            L += [f"  - {t}" for t in p["takeaways"]]
        if p.get("caveats"):
            L.append(f"- **Sharer's caveats:** {p['caveats']}")
        if p.get("figures"):
            L.append("- **Figures worth showing:**")
            L += [f"  - `{f['id']}`" + (f": {f['why']}" if f.get("why") else "") for f in p["figures"]]
        L.append("")
    if not for_claude:
        blob = json.dumps(g, ensure_ascii=False, indent=1).replace("--", "-\\u002d")
        L += [f"<!-- {FORMAT}", blob, "-->", ""]
    return "\n".join(L)


def guide(key: str) -> str:
    return guide_md(guide_data(key))


# ---------------------------------------------------------------- reading one back

def _s(v, limit: int = 4000) -> str:
    return str(v).strip()[:limit] if isinstance(v, (str, int, float)) else ""


def _url(v) -> str:
    """Only plain web links from someone else's file: no javascript:, data: and the like."""
    v = _s(v, 2000)
    return v if urllib.parse.urlsplit(v).scheme in ("http", "https") else ""


def _strs(v, n: int, limit: int = 300) -> list[str]:
    if isinstance(v, str):
        v = [v]
    return [x for x in (_s(i, limit) for i in (v or [])[:n] if isinstance(v, list)) if x]


def parse(text: str) -> dict:
    """A guide from its Markdown (or bare JSON), keeping only known fields with the
    right types. Raises ShareError when it isn't a usable guide."""
    text = (text or "").strip().lstrip("﻿")
    m = GUIDE_RE.search(text)
    try:
        data = json.loads(m.group(1) if m else text)
    except json.JSONDecodeError:
        raise ShareError("couldn't find a guide in that: paste the whole guide from a Share button, "
                         "including the comment block at the end")
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ShareError("that isn't a Daily Paper guide")
    if int(data.get("version") or 0) > VERSION:
        raise ShareError("this guide comes from a newer version of the Daily Paper; update to import it")
    date = _s(data.get("date"), 10)
    papers_in = data.get("papers")
    if not isinstance(papers_in, list) or not papers_in:
        raise ShareError("the guide has no papers")
    papers, seen = [], set()
    for i, p in enumerate(papers_in[:MAX_PAPERS], 1):
        if not isinstance(p, dict):
            raise ShareError(f"paper #{i} is malformed")
        pid = strip_version(_s(p.get("id"), 40))
        if not PAPER_ID_RE.match(pid):
            raise ShareError(f"paper #{i} has an unknown id {pid!r} (arXiv ids look like 2401.01234)")
        if pid in seen:
            continue
        seen.add(pid)
        q = {"id": pid, "title": _s(p.get("title"), 400), "authors": _strs(p.get("authors"), 200, 200)}
        for k in ("tldr", "caveats"):
            if _s(p.get(k)):
                q[k] = _s(p.get(k), 1500)
        q["takeaways"] = _strs(p.get("takeaways"), 8, 1500)
        q["labs"] = _strs(p.get("labs"), 3, 120)
        if _s(p.get("venue")):
            q["venue"] = _s(p.get("venue"), 200)
        if _url(p.get("code")):
            q["code"] = _url(p.get("code"))
        figs = p.get("figures") if isinstance(p.get("figures"), list) else []
        q["figures"] = [{"id": _s(f.get("id"), 40), "why": _s(f.get("why"), 1000)}
                        for f in figs[:4] if isinstance(f, dict) and FIG_ID_RE.match(_s(f.get("id"), 40))]
        papers.append(q)
    return {"format": FORMAT, "version": VERSION, "date": date if DATE_RE.match(date) else "",
            "editors_note": _s(data.get("editors_note"), 2000), "shared_by": _s(data.get("shared_by"), 60),
            "papers": papers}


def fingerprint(g: dict) -> str:
    """Which issue a guide is: its date, note and papers. Ignores wording and fields that
    later versions may add, so the same guide is recognized however it was read."""
    body = {"date": g.get("date", ""), "note": g.get("editors_note", ""),
            "papers": [p["id"] for p in g.get("papers", [])]}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()[:6]


# ---------------------------------------------------------------- saved guides

def built_from(guide_id: str) -> str | None:
    """The published issue already built from this guide, if any."""
    from common import is_published
    for f in sorted(ISSUE_JSON.glob("*.json")):
        if read_json(f, {}).get("guide") == guide_id and is_published(f.stem):
            return f.stem
    return None


def save(text: str, shared_by: str = "") -> dict:
    """Store a friend's guide in data/imports/. Returns {"id", "papers", "existing",
    "issue"}: the same guide saved before returns its first id, and "issue" names the
    issue already built from it (so the caller needn't build it again)."""
    g = parse(text)
    if _s(shared_by, 60):
        g["shared_by"] = _s(shared_by, 60)
    fp = fingerprint(g)
    for f in sorted(IMPORTS.glob("*.json")) if IMPORTS.exists() else []:
        if GUIDE_ID_RE.match(f.stem) and fingerprint(read_json(f, {})) == fp:
            return {"id": f.stem, "papers": len(g["papers"]), "existing": True, "issue": built_from(f.stem)}
    gid = f"{dt.datetime.now():%Y%m%d-%H%M%S}-{fp}"
    write_json(IMPORTS / f"{gid}.json", {**g, "saved_at": now_iso()})
    return {"id": gid, "papers": len(g["papers"]), "existing": False, "issue": None}


def load(guide_id: str) -> dict:
    if not GUIDE_ID_RE.match(guide_id or ""):
        raise SystemExit(f"not a guide id: {guide_id!r} (save the guide first: share.py import-guide <file>)")
    g = read_json(IMPORTS / f"{guide_id}.json", None)
    if g is None:
        raise SystemExit(f"no saved guide {guide_id} in data/imports/")
    return g


def main() -> None:
    utf8_stdout()
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == "guide":
        print(guide(a[1]))
    elif len(a) >= 2 and a[0] == "import-guide":
        who = a[a.index("--from") + 1] if "--from" in a and a.index("--from") + 1 < len(a) else ""
        try:
            r = save(Path(a[1]).read_text(encoding="utf-8"), who)
        except ShareError as e:
            raise SystemExit(f"import failed: {e}")
        print(f"GUIDE ID: {r['id']}" + (" (saved before)" if r["existing"] else ""))
        if r["issue"]:
            print(f"ALREADY BUILT: issue {r['issue']} was made from this guide. Don't build it again.")
    elif len(a) >= 2 and a[0] == "show":
        g = load(a[1])
        built = built_from(a[1])
        if built:
            print(f"ALREADY BUILT: issue {built} was made from this guide. Don't build it again.\n")
        print(guide_md(g, for_claude=True))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
