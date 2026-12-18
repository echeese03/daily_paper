"""Render an issue: data/issues/<key>.json -> site/<key>.html + archive/<date>/daily-paper[-N].md,
then rebuild site/index.html and refresh every issue's prev/next navigation.

Usage: python scripts/render.py <key|path.json> [--preview]
       python scripts/render.py --all          re-render every published issue (no side effects)

<key> is the issue's date, or <date>-N for the Nth issue of that day.

  --preview   don't mark papers as seen or attach pending replies to this issue

Figures: each paper may list {"id": "<figure id from paper.py>", "note": "..."}.
The caption, label and images are taken from data/papers/<id>/paper.json, so what
the reader sees under a figure is always the paper's own caption. A figure id that
doesn't exist, or has no image, stops the render.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import shutil
import sys
import urllib.parse
from pathlib import Path
from string import Template

import feedback
import metadata
from common import (ARXIV_ID_RE, CANDIDATES, DATE_RE, ISSUE_JSON, ISSUE_RE, PAPERS, SEEN, SITE, STATE, issue_md_path,
                    issue_key, ordinal, published_issues, split_issue,
                    TEMPLATES, http_get, read_json, strip_version, utf8_stdout, write_json)

REQUIRED = ["id", "tldr", "summary", "key_results", "why_you", "why_future"]
MATH = re.compile(r"(\$\$.+?\$\$|\$[^$\n]+?\$)", re.S)
LINK_LABELS = [("abs", "arXiv abstract"), ("landing", "Published version"), ("pdf", "PDF"), ("html", "Full text (HTML)"),
               ("code", "Code"), ("project", "Project page"), ("hf", "Hugging Face")]


class RenderError(Exception):
    pass


# ---------------------------------------------------------------- text helpers

def esc(s) -> str:
    return html.escape(str(s or ""), quote=True)


def inline(s: str) -> str:
    """Escape, then a little Markdown (**b**, *i*, `code`, [t](url)); $math$ left for KaTeX."""
    parts = MATH.split(str(s or ""))
    out = []
    for i, part in enumerate(parts):
        if i % 2:
            out.append(esc(part))
            continue
        t = esc(part)
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", t)
        t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', t)
        out.append(t)
    return "".join(out)


def paras(s: str) -> str:
    return "".join(f"<p>{inline(p.strip())}</p>" for p in re.split(r"\n\s*\n", str(s or "")) if p.strip())


def nice_date(d: str) -> str:
    x = dt.date.fromisoformat(d)
    return f"{x:%A}, {x:%B} {x.day}, {x.year}"


def short_date(d: str) -> str:
    x = dt.date.fromisoformat(d)
    return f"{x:%b} {x.day}"


def authors_str(a) -> str:
    if isinstance(a, str):
        return a
    a = list(a or [])
    return ", ".join(a[:5]) + (f" + {len(a) - 5} more" if len(a) > 5 else "")


# ---------------------------------------------------------------- figures

def sanitize_svg(svg: str) -> str:
    svg = re.sub(r"<script\b.*?</script>", "", svg, flags=re.S | re.I)
    svg = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*')", "", svg, flags=re.I)
    svg = re.sub(r"(href\s*=\s*[\"'])\s*javascript:[^\"']*", r"\1#", svg, flags=re.I)
    if "xmlns=" not in svg[:300]:
        svg = svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
    return svg


def _manifest_path(pid: str) -> Path:
    # Saved next to the figure files in site/, which is committed: data/papers/ (the paper
    # cache) is not, so an issue made on another machine can still be re-rendered here.
    return SITE / "figures" / pid / "figures.json"


def _figures_from_manifest(pid: str, refs: list):
    man = read_json(_manifest_path(pid), {})
    out = []
    for ref in refs:
        fid = ref["id"] if isinstance(ref, dict) else str(ref)
        m = man.get(fid)
        if not m:
            return None
        files = []
        for x in m["files"]:
            p = SITE / "figures" / pid / x["name"]
            if not p.exists():
                return None
            files.append({"kind": "svg", "path": p, "inline": p.read_text(encoding="utf-8")}
                         if x["kind"] == "svg" else {"kind": "img", "path": p})
        out.append({"id": fid, "label": m["label"], "caption": m["caption"],
                    "note": (ref.get("note") if isinstance(ref, dict) else "") or "",
                    "files": files, "source": m["source"]})
    return out


def _save_manifest(pid: str, figs: list[dict]) -> None:
    path = _manifest_path(pid)
    man = read_json(path, {})
    for f in figs:
        man[f["id"]] = {"label": f["label"], "caption": f["caption"], "source": f["source"],
                        "files": [{"kind": x["kind"], "name": x["path"].name} for x in f["files"]]}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, man)


def resolve_figures(paper: dict, date: str) -> list[dict]:
    refs = paper.get("figures") or []
    if not refs:
        return []
    pid = paper["id"]
    pj = PAPERS / pid / "paper.json"
    if not pj.exists():
        cached = _figures_from_manifest(pid, refs)
        if cached is not None:
            return cached
        raise RenderError(f"{pid}: figures requested but {pj} missing. Run: python scripts/paper.py {pid}")
    rec = read_json(pj, {})
    figs = {f["id"]: f for f in rec.get("figures", [])}
    out = []
    for ref in refs:
        fid = ref["id"] if isinstance(ref, dict) else str(ref)
        f = figs.get(fid)
        if not f:
            raise RenderError(f"{pid}: figure id {fid!r} is not in the paper. Valid ids: {', '.join(figs) or 'none'}")
        if not f["images"]:
            raise RenderError(f"{pid}: figure {fid} has no extractable image; choose another or drop it")
        files = []
        for k, im in enumerate(f["images"], 1):
            base = f"{fid.replace('.', '-')}-{k}"
            if im["kind"] == "svg":
                dest = SITE / "figures" / pid / f"{base}.svg"
                svg = sanitize_svg(im["svg"])
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(svg, encoding="utf-8")
                files.append({"kind": "svg", "path": dest, "inline": svg})
            else:
                ext = Path(urllib.parse.urlsplit(im["url"]).path).suffix.lower() or ".png"
                if ext not in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"):
                    ext = ".png"
                dest = SITE / "figures" / pid / f"{base}{ext}"
                if not dest.exists():
                    try:
                        _, body = http_get(im["url"], timeout=60)
                    except Exception as e:
                        raise RenderError(f"{pid}: could not download {fid} image {im['url']}: {e}")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(body)
                files.append({"kind": "img", "path": dest})
        out.append({"id": fid, "label": f["label"], "caption": f["caption"],
                    "note": (ref.get("note") if isinstance(ref, dict) else "") or "",
                    "files": files, "source": rec.get("html_url") or f"https://arxiv.org/html/{pid}"})
    _save_manifest(pid, out)
    return out


def figure_html(f: dict, title: str) -> str:
    imgs = []
    for x in f["files"]:
        rel = x["path"].relative_to(SITE).as_posix()
        if x["kind"] == "svg":
            imgs.append(f'<div class="svgwrap">{x["inline"]}</div>')
        else:
            imgs.append(f'<img src="{esc(rel)}" alt="{esc(f["label"])} from {esc(title)}" loading="lazy">')
    note = f'<span class="ed"><b>Why this figure:</b> {inline(f["note"])}</span>' if f["note"] else ""
    return (f'<figure class="fig"><div class="imgs">{"".join(imgs)}</div>'
            f'<figcaption><span class="src">{esc(f["label"])} (from the paper):</span> '
            f'{esc(f["caption"])} <a href="{esc(f["source"])}#{esc(f["id"])}">source</a>{note}</figcaption></figure>')


# ---------------------------------------------------------------- issue assembly

def load_issue(arg: str) -> tuple[dict, Path]:
    path = Path(arg) if arg.endswith(".json") else ISSUE_JSON / f"{arg}.json"
    if not path.exists():
        raise RenderError(f"no issue file {path}")
    issue = json.loads(path.read_text(encoding="utf-8"))
    if not DATE_RE.match(issue.get("date", "")):
        raise RenderError("issue needs a 'date' (YYYY-MM-DD)")
    if ISSUE_RE.match(path.stem) and split_issue(path.stem)[0] == issue["date"]:
        issue["key"] = path.stem
    else:
        issue["key"] = issue_key(issue["date"], int(issue.get("edition") or 1))
    issue["edition"] = split_issue(issue["key"])[1]
    if not issue.get("papers"):
        raise RenderError("issue has no papers")
    cands = {c["id"]: c for c in read_json(CANDIDATES / f"{issue['date']}.json", {}).get("candidates", [])}
    guide = shared_guide(issue)
    for i, p in enumerate(issue["papers"], 1):
        p["id"] = strip_version(str(p.get("id", "")))
        missing = [k for k in REQUIRED if not p.get(k)]
        if missing:
            raise RenderError(f"paper #{i} ({p['id']}): missing {', '.join(missing)}")
        c = cands.get(p["id"]) or (shared_candidate(p["id"], guide.get(p["id"], {})) if guide else {})
        if not p.get("title") or p["title"] == p["id"]:  # the id stands in when nothing better was known
            p["title"] = c.get("title") or p["id"]
        if not p.get("authors"):
            p["authors"] = c.get("authors", [])
        p.setdefault("categories", c.get("categories", []))
        p.setdefault("topics", c.get("matched_topics", []))
        p.setdefault("published", c.get("published", ""))
        default = ({"abs": f"https://arxiv.org/abs/{p['id']}", "pdf": f"https://arxiv.org/pdf/{p['id']}",
                    "html": f"https://arxiv.org/html/{p['id']}"} if ARXIV_ID_RE.match(p["id"])
                   else {"landing": f"https://openalex.org/{p['id']}"})
        links = dict(c.get("links") or default)
        links.update(p.get("links") or {})
        if not links.get("abs") and not links.get("landing"):
            raise RenderError(f"paper #{i} ({p['id']}): needs links.abs or links.landing")
        p["links"] = links
        oa = c.get("openalex") or {}
        p["labs"] = resolve_labs(p.get("labs"), oa.get("labs", []))
        venue = p.get("venue") or oa.get("venue") or (c.get("s2") or {}).get("venue") or ""
        if isinstance(venue, str):
            venue = {"name": venue, "url": links.get("landing", "")} if venue else {}
        p["venue"] = venue
        sig = {}
        if c.get("hf"):
            sig["hf_upvotes"] = c["hf"].get("upvotes", 0)
            if c["hf"].get("org"):
                sig["org"] = c["hf"]["org"]
        if c.get("s2"):
            sig["max_author_hindex"] = c["s2"].get("max_author_hindex")
        p["signals"] = {**sig, **(p.get("signals") or {})}
    return issue, path


def shared_guide(issue: dict) -> dict[str, dict]:
    """For an issue built from a friend's guide: the guide's papers by id."""
    if not issue.get("guide"):
        return {}
    import share
    try:
        return {g["id"]: g for g in share.load(issue["guide"])["papers"]}
    except SystemExit:
        return {}


def shared_candidate(pid: str, g: dict) -> dict:
    """Title, authors, labs, venue and links for a paper of a shared issue, which isn't in
    this machine's candidate list: from the guide, then OpenAlex (cached in data/papers/),
    then the paper's own page."""
    import fetch
    c = {"id": pid, "title": g.get("title", ""), "authors": list(g.get("authors") or []), "categories": [],
         "matched_topics": [], "published": "", "code_urls": [g["code"]] if g.get("code") else []}
    cache = PAPERS / pid / "openalex.json"
    oa = read_json(cache, None)
    if oa is None:
        try:
            oa = metadata.lookup(pid) or {}
        except Exception as e:
            print(f"note: no OpenAlex metadata for {pid} ({e})", file=sys.stderr)
            oa = None  # not cached: try again on the next render
        if oa is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            write_json(cache, oa)
    if oa:
        c["openalex"] = oa["signals"]
        c["title"] = c["title"] or oa.get("title", "")
        c["authors"] = c["authors"] or oa.get("authors", [])
        c["published"] = oa.get("published", "")
    if not c["title"]:
        c["title"] = read_json(PAPERS / pid / "paper.json", {}).get("title", "")
    c["links"] = fetch.links(c)
    return c


def resolve_labs(given, known: list[dict]) -> list[dict]:
    """The paper's 1-3 main labs as [{name, url}]. Taken from the entry when Claude wrote
    them (names, or {name, url}), else from OpenAlex; names get a homepage link."""
    if given is None:
        return [{"name": l["name"], "url": l.get("url", "")} for l in known[:3]]
    if isinstance(given, str):
        given = [x.strip() for x in given.split(",") if x.strip()]
    out = []
    for g in given[:3]:
        if isinstance(g, dict):
            out.append({"name": g.get("name", ""), "url": g.get("url", "")}
                       if g.get("url") else metadata.lab_link(g.get("name", ""), known))
        elif str(g).strip():
            out.append(metadata.lab_link(str(g).strip(), known))
    return [l for l in out if l["name"]]


def same_day(key: str, keys: list[str]) -> int:
    """How many issues share this issue's date."""
    d = split_issue(key)[0]
    return sum(1 for k in keys if split_issue(k)[0] == d)


def edition_label(key: str, keys: list[str]) -> str:
    """'' for a day's only issue, else '1st issue of the day', '2nd issue of the day'…"""
    n = split_issue(key)[1]
    return f"{ordinal(n)} issue of the day" if n > 1 or same_day(key, keys) > 1 else ""


def short_label(key: str) -> str:
    d, n = split_issue(key)
    return short_date(d) + (f" ({ordinal(n)})" if n > 1 else "")


def long_label(key: str) -> str:
    d, n = split_issue(key)
    return nice_date(d) + (f", {ordinal(n)} issue" if n > 1 else "")


NAV = [("latest.html", "Latest", "latest"), ("index.html", "All issues", "issues"),
       ("graph.html", "Graph", "graph"), ("desk.html", "Desk", "desk"), ("profile.html", "Profile", "profile"),
       ("usage.html", "Usage", "usage")]
STATIC_ASSETS = ("style.css", "ui.js", "app.js", "desk.js", "profile.js", "usage.js", "share.js", "graph.js")
APP_PAGES = {  # page -> (title, script)
    "graph": ("Graph", "graph.js"), "desk": ("Desk", "desk.js"), "profile": ("Profile", "profile.js"),
    "usage": ("Usage", "usage.js")}


KATEX = '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">\n<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>\n<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"\n  onload="renderMathInElement(document.body,{delimiters:[{left:\'$$\',right:\'$$\',display:true},{left:\'$\',right:\'$\',display:false}],ignoredTags:[\'textarea\',\'script\',\'style\',\'code\'],throwOnError:false})"></script>'


def topnav(active: str) -> str:
    links = []
    for href, label, key in NAV:
        cur = ' aria-current="page"' if key == active else ""
        badge = '<span class="badge" data-badge hidden></span>' if key == "desk" else ""
        links.append(f'<a href="{href}"{cur}>{label}{badge}</a>')
    return f'<nav class="topnav" aria-label="Sections">{"".join(links)}<span class="run-dot" data-run-dot hidden title="A run is in progress">● running</span></nav>'


def page(title: str, issue_date: str, meta: str, body: str, active: str = "", script: str = "") -> str:
    t = Template((TEMPLATES / "page.html").read_text(encoding="utf-8"))
    scripts = f'<script src="./assets/{script}"></script>' if script else ""
    return t.substitute(title=esc(title), issue=esc(issue_date), meta=meta, body=body, root=".",
                        topnav=topnav(active), scripts=scripts, page=esc(active),
                        katex="" if active in APP_PAGES else KATEX)


def graph_data() -> str:
    """The Graph page's data, embedded so the page also works opened as a file. A failure
    here only leaves the graph empty; it never stops a publish."""
    try:
        import graph
        data = graph.build(sys.modules[__name__])
    except Exception as e:
        print(f"note: the Graph page wasn't updated ({e}).", file=sys.stderr)
        data = {"nodes": [], "edges": [], "topics": [], "error": str(e)}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f'\n<script type="application/json" id="graph-data">{blob}</script>'


def install_static() -> None:
    """Copy assets and write the app pages (Desk, Profile, Usage) and latest.html."""
    (SITE / "assets").mkdir(parents=True, exist_ok=True)
    for name in STATIC_ASSETS:
        shutil.copyfile(TEMPLATES / name, SITE / "assets" / name)
    for key, (title, script) in APP_PAGES.items():
        body = (TEMPLATES / f"{key}.body.html").read_text(encoding="utf-8")
        if key == "graph":
            body += graph_data()
        (SITE / f"{key}.html").write_text(
            page(f"The Daily Paper · {title}", "", f"<span>{title}</span>", body, key, script), encoding="utf-8")
    dates = published_issues()
    target = f"{dates[-1]}.html" if dates else "index.html"
    (SITE / "latest.html").write_text(
        f'<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url={target}">'
        f'<title>Latest issue</title><a href="{target}">Latest issue</a>', encoding="utf-8")
    if not (SITE / "index.html").exists() or not dates:
        (SITE / "index.html").write_text(index_html(dates), encoding="utf-8")


def nav(key: str, keys: list[str]) -> str:
    i = keys.index(key) if key in keys else len(keys)
    bits = [f"<span>{esc(nice_date(split_issue(key)[0]))}</span>", f"<span>Issue #{i + 1}</span>"]
    if edition_label(key, keys):
        bits.append(f'<span class="edition">{edition_label(key, keys)}</span>')
    navs = []
    if i > 0:
        navs.append(f'<a href="{keys[i - 1]}.html">← {short_label(keys[i - 1])}</a>')
    navs.append('<a href="index.html">All issues</a>')
    if i + 1 < len(keys):
        navs.append(f'<a href="{keys[i + 1]}.html">{short_label(keys[i + 1])} →</a>')
    return "".join(bits) + f'<nav>{" · ".join(navs)}</nav>'


def mailbag_html(rows: list[dict]) -> str:
    if not rows:
        return ""
    out = ['<h2 class="sec" id="mailbag">Replies to your notes</h2>']
    for row in rows:
        it, r = row["item"], row["response"]
        ctx = f"{short_label(it['issue'])} issue"
        if it.get("paper_id"):
            p = feedback.issue_papers(it["issue"]).get(it["paper_id"], {})
            ctx = f'On “{p.get("title", it["paper_id"])}” · {ctx}'
        said = it.get("text") or ""
        if it.get("rating") is not None:
            said = (f"Rated {it['rating']}/5. " + said).strip()
        changes = "".join(f"<li>{inline(c)}</li>" for c in r.get("changes", []))
        out.append(
            f'<div class="mail"><div class="ctx"><a href="{it["issue"]}.html">{esc(ctx)}</a></div>'
            f"<blockquote>{esc(said)}</blockquote>"
            f'<div class="reply"><span class="who">Claude</span>{inline(r.get("text", ""))}'
            f'{f"<ul class=changes>{changes}</ul>" if changes else ""}</div></div>')
    return "\n".join(out)


def fb_widget(pid: str | None, label: str) -> str:
    stars = "".join(f'<button type="button" data-v="{v}" aria-label="{v} star{"s" if v > 1 else ""}">★</button>'
                    for v in range(1, 6))
    stars_row = (f'<div class="row"><span>Rate this paper</span><span class="stars">{stars}</span>'
                 f'<span class="saved" aria-live="polite"></span></div>') if pid else \
        '<div class="row"><span class="saved" aria-live="polite"></span></div>'
    return (f'<section class="fb" data-paper="{esc(pid or "")}">{stars_row}<div class="thread"></div>'
            f'<form><textarea aria-label="{esc(label)}" placeholder="{esc(label)}"></textarea>'
            f'<button class="send" type="submit">Send</button></form></section>')


FB_HINT = "Comment, question, or feedback (e.g. 'more like this', 'not relevant because…', 'how does this compare to X?')"


def main_link(p: dict) -> str:
    return "abs" if p["links"].get("abs") else "landing"


def paper_link(p: dict) -> str:
    """Where the title points: the paper itself (PDF), else its best page."""
    l = p.get("links") or {}
    return next((l[k] for k in ("pdf", "html", "landing", "abs") if l.get(k)), "")


def labs_md(p: dict) -> str:
    labs = [f"[{l['name']}]({l['url']})" if l.get("url") else l["name"] for l in p.get("labs") or []]
    if labs:
        return " · " + ", ".join(labs)
    return f" · {p['affiliations']}" if p.get("affiliations") else ""


def paper_html(n: int, p: dict, figs: list[dict]) -> str:
    tags = "".join(f'<span class="tag">{esc(t)}</span>' for t in p.get("tags", []))
    cats = ", ".join(p.get("categories", [])[:3])
    sig = p.get("signals", {})
    chips = [f'<a href="{esc(l["url"])}">{esc(l["name"])}</a>' if l.get("url") else esc(l["name"])
             for l in p.get("labs") or []]
    if not chips and sig.get("org"):
        chips.append(esc(sig["org"]))
    v = p.get("venue") or {}
    if v.get("name"):
        chips.append(f'<a href="{esc(v["url"])}">{esc(v["name"])}</a>' if v.get("url") else esc(v["name"]))
    if sig.get("hf_upvotes"):
        chips.append(f'▲ {sig["hf_upvotes"]} on Hugging Face')
    if p["links"].get("code"):
        chips.append("code released")
    sc = p.get("scores") or {}
    if sc:
        chips.append(f'relevance {sc.get("relevance", "?")}/10 · significance {sc.get("significance", "?")}/10')
    links = "".join(
        f'<a{" class=primary" if k == main_link(p) else ""} href="{esc(p["links"][k])}">{lbl}</a>'
        for k, lbl in LINK_LABELS if p["links"].get(k))
    results = "".join(f"<li>{inline(r)}</li>" for r in p["key_results"])
    byline = esc(authors_str(p.get("authors")))
    if p.get("affiliations") and not p.get("labs"):  # issues from before labs were linked
        byline += f' · {esc(p["affiliations"])}'
    if cats:
        byline += f" · {esc(cats)}"
    caveats = f'<h4>Caveats</h4><div class="caveat">{paras(p["caveats"])}</div>' if p.get("caveats") else ""
    figs_html = "".join(figure_html(f, p["title"]) for f in figs)
    return f"""
<article class="paper" id="p{n}">
  <div class="kicker"><span class="num">{n}</span>{tags}</div>
  <h3>{f'<a href="{esc(paper_link(p))}" target="_blank" rel="noopener" title="Open the paper">{inline(p["title"])}</a>' if paper_link(p) else inline(p["title"])}</h3>
  <div class="byline">{byline}</div>
  {f'<div class="signals">{"".join(f"<span>{c}</span>" for c in chips)}</div>' if chips else ''}
  <div class="tldr-box">{inline(p['tldr'])}</div>
  {figs_html}
  <h4>Summary</h4>{paras(p['summary'])}
  <h4>Key results</h4><ul class="results">{results}</ul>
  <div class="why">
    <div><h4>Why it matters to you</h4>{paras(p['why_you'])}</div>
    <div><h4>Why it matters for the future</h4>{paras(p['why_future'])}</div>
  </div>
  {caveats}
  <div class="links">{links}</div>
  {fb_widget(p['id'], FB_HINT)}
</article>"""


def shared_note(issue: dict) -> str:
    """Imported issues: whose selection it is (the commentary was written for this reader)."""
    if not issue.get("imported_at"):
        return ""
    who = esc(issue.get("shared_by") or "a friend")
    src = issue.get("shared_from_date")
    when = f" from their {esc(nice_date(src))} issue" if src and DATE_RE.match(src) else ""
    return (f'<p class="shared-note">Papers picked by <b>{who}</b>{when}. '
            f'Claude reread each paper and wrote the commentary for you. Ratings and comments here get '
            f'replies but don\'t change your profile.</p>')


TOOLS = ('<span class="tools"><button type="button" class="btn small" data-share>Share</button>'
         '<button type="button" class="btn small" data-import>Import</button></span>')


def issue_html(issue: dict, figs: dict, mailbag: list[dict], dates: list[str]) -> str:
    toc = "".join(f'<li><span><a href="#p{i}">{inline(p["title"])}</a>'
                  f'<span class="tldr">{inline(p["tldr"])}</span></span></li>'
                  for i, p in enumerate(issue["papers"], 1))
    body = [shared_note(issue),
            f'<p class="note">{inline(issue.get("editors_note", ""))}</p>' if issue.get("editors_note") else "",
            mailbag_html(mailbag),
            f'<h2 class="sec">In this issue</h2><ol class="toc">{toc}</ol>',
            '<h2 class="sec">Papers</h2>',
            *[paper_html(i, p, figs[p["id"]]) for i, p in enumerate(issue["papers"], 1)],
            '<h2 class="sec">About this issue</h2>',
            fb_widget(None, "Feedback on the issue as a whole: topics you want more or less of, format, depth…")]
    key = issue["key"]
    return page(f"The Daily Paper · {long_label(key)}", key, nav(key, dates) + TOOLS,
                "\n".join(b for b in body if b), "latest" if key == (dates[-1] if dates else "") else "",
                "share.js")


# ---------------------------------------------------------------- markdown copy

def issue_md(issue: dict, figs: dict, mailbag: list[dict]) -> str:
    L = [f"# The Daily Paper: {long_label(issue['key'])}", ""]
    if issue.get("imported_at"):
        L += [f"*Papers picked by {issue.get('shared_by') or 'a friend'}; commentary written for you.*", ""]
    if issue.get("editors_note"):
        L += [f"> {issue['editors_note']}", ""]
    L += ["*Rate papers below (fill in the number after “Your rating”), or use the web page. "
          "Ratings and notes are picked up on the next `/daily-paper` or `/daily-paper respond`.*", ""]
    if mailbag:
        L += ["## Replies to your notes", ""]
        for row in mailbag:
            it, r = row["item"], row["response"]
            said = ((f"Rated {it['rating']}/5. " if it.get("rating") is not None else "") + (it.get("text") or "")).strip()
            L += [f"> {said}", f">", f"> — your note, {short_label(it['issue'])} issue", "",
                  f"**Claude:** {r.get('text', '')}"]
            L += [f"- {c}" for c in r.get("changes", [])] + [""]
    L += ["## In this issue", ""]
    for i, p in enumerate(issue["papers"], 1):
        L.append(f"{i}. **{p['title']}**: {p['tldr']}")
    L.append("")
    for i, p in enumerate(issue["papers"], 1):
        links = " · ".join(f"[{lbl}]({p['links'][k]})" for k, lbl in LINK_LABELS if p["links"].get(k))
        title = f"[{p['title']}]({paper_link(p)})" if paper_link(p) else p["title"]
        L += ["---", "", f"## {i}. {title}", "",
              f"*{authors_str(p.get('authors'))}*" + labs_md(p)
              + (f" · {p['venue']['name']}" if (p.get("venue") or {}).get("name") else ""),
              "", links, "", f"**TL;DR:** {p['tldr']}", ""]
        for f in figs[p["id"]]:
            for x in f["files"]:
                rel = "../../site/" + x["path"].relative_to(SITE).as_posix()
                L.append(f"![{f['label']}]({rel})")
            L += ["", f"*{f['label']} (from the paper): {f['caption']}*"]
            if f["note"]:
                L.append(f"**Why this figure:** {f['note']}")
            L.append("")
        L += ["### Summary", p["summary"], "", "### Key results"]
        L += [f"- {r}" for r in p["key_results"]]
        L += ["", "### Why it matters to you", p["why_you"], "",
              "### Why it matters for the future", p["why_future"], ""]
        if p.get("caveats"):
            L += ["### Caveats", p["caveats"], ""]
        L += [f"<!-- feedback paper={p['id']} -->", "**Your rating (1-5):** ", "",
              "**Your note:** ", "<!-- /feedback -->", ""]
    L += ["---", "", "## Feedback on this issue", "<!-- feedback paper=general -->",
          "**Your note:** ", "<!-- /feedback -->", ""]
    return "\n".join(L)


# ---------------------------------------------------------------- archive

def index_html(dates: list[str]) -> str:
    items = []
    for d in reversed(dates):
        iss = read_json(ISSUE_JSON / f"{d}.json", {})
        note = iss.get("editors_note", "")
        first = re.split(r"(?<=[.!?])\s", note, maxsplit=1)[0] if note else ""
        titles = "".join(f"<li>{inline(p.get('title', p.get('id')))}</li>" for p in iss.get("papers", []))
        ed = edition_label(d, dates)
        if iss.get("imported_at"):
            ed = (ed + " · " if ed else "") + f"shared by {esc(iss.get('shared_by') or 'a friend')}"
        items.append(f'<li><div class="d"><a href="{d}.html">{esc(nice_date(split_issue(d)[0]))}</a>'
                     f'{f" <span class=edition>{ed}</span>" if ed else ""}</div>'
                     f'{f"<p class=n>{inline(first)}</p>" if first else ""}<ul class="t">{titles}</ul></li>')
    body = ('<h2 class="sec">All issues</h2>'
            f'<ul class="issue-list">{"".join(items) or "<li>No issues yet.</li>"}</ul>')
    meta = f"<span>{len(dates)} issue{'s' if len(dates) != 1 else ''}</span>"
    if dates:
        meta += f'<nav><a href="{dates[-1]}.html">Latest issue →</a></nav>'
    meta += '<span class="tools"><button type="button" class="btn small" data-import>Import an issue</button></span>'
    return page("The Daily Paper · All issues", "", meta, body, "issues", "share.js")


# ---------------------------------------------------------------- main

def render_one(key_or_path: str, preview: bool, dates: list[str], quiet=False) -> dict:
    issue, path = load_issue(key_or_path)
    key, date = issue["key"], issue["date"]
    if not quiet and not preview:  # persist filled-in title/authors/links/topics
        issue["published"] = True
        write_json(path, {k: v for k, v in issue.items() if k != "key"})
    figs = {p["id"]: resolve_figures(p, date) for p in issue["papers"]}
    # An imported (shared) issue only ever adds: it never takes replies meant for your own issues.
    mailbag = feedback.assign_mailbag(key, assign=not preview and not issue.get("imported_at"))
    (SITE / f"{key}.html").write_text(issue_html(issue, figs, mailbag, dates), encoding="utf-8")
    if not quiet:
        md = issue_md_path(key)
        if not issue.get("imported_at") or md.exists():  # a brand-new shared issue has no old copy
            feedback.sync_markdown()  # keep ratings typed into the old copy before overwriting it
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(issue_md(issue, figs, mailbag), encoding="utf-8")
    return issue


def render_all() -> None:
    """Rebuild every published issue's page and Markdown copy, the index and the app
    pages. No side effects: no mailbag assignment, seen list or state changes."""
    SITE.mkdir(parents=True, exist_ok=True)
    keys = published_issues()
    for k in keys:
        try:
            render_one(k, True, keys)
        except RenderError as e:
            print(f"render {k} failed: {e}", file=sys.stderr)
    (SITE / "index.html").write_text(index_html(keys), encoding="utf-8")
    install_static()


def main() -> None:
    utf8_stdout()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    preview = "--preview" in sys.argv
    SITE.mkdir(exist_ok=True)
    if "--all" in sys.argv:
        render_all()
        print(json.dumps({"rendered": published_issues()}))
        return
    if not args:
        raise SystemExit(__doc__)
    try:
        issue = publish(args[0], preview)
    except RenderError as e:
        raise SystemExit(f"render failed: {e}")
    if not preview and not issue.get("imported_at"):  # shared issues leave seen/state alone
        seen = read_json(SEEN, {})
        for p in issue["papers"]:
            seen.setdefault(p["id"], issue["date"])
        write_json(SEEN, seen)
        state = read_json(STATE, {})
        state["last_issue"] = max(issue["date"], state.get("last_issue", ""))
        write_json(STATE, state)
    d = issue["key"]
    print(json.dumps({"issue": d, "html": str(SITE / f"{d}.html"), "markdown": str(issue_md_path(d)),
                      "papers": len(issue["papers"]),
                      "figures": sum(len(p.get("figures") or []) for p in issue["papers"]),
                      "url_if_served": f"http://localhost:8787/{d}.html"}, indent=1))


def publish(arg: str, preview: bool) -> dict:
    """Render one issue, then refresh the other issues' prev/next links, the index and
    the static pages. Raises RenderError if the issue itself can't be rendered."""
    SITE.mkdir(exist_ok=True)
    target = load_issue(arg)[0]["key"]
    dates = sorted(set(published_issues()) | {target}, key=split_issue)
    issue = render_one(arg, preview, dates)
    for d in dates:  # refresh prev/next links on the other issues; never fails this render
        if d != issue["key"]:
            try:
                render_one(d, True, dates, quiet=True)
            except RenderError as e:
                print(f"note: issue {d} was published but its page wasn't refreshed ({e}). "
                      "That only affects its prev/next links; nothing to do for this run.", file=sys.stderr)
    (SITE / "index.html").write_text(index_html(dates), encoding="utf-8")
    install_static()
    return issue


if __name__ == "__main__":
    main()
