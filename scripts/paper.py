"""Fetch a paper's arXiv HTML and extract full text + figures with VERBATIM captions.

Usage: python scripts/paper.py <id> [<id> ...]

<id> is an arXiv id, or an OpenAlex id (W...) for a paper that isn't on arXiv: for
those it prints where to read the paper (open-access copy or publisher page).

Writes data/papers/<id>/paper.json (sections, figures) and paper.txt (readable
full text with line numbers per section), then prints an outline: sections with
the line they start on in paper.txt, and every figure's id + exact caption.

Figures in an issue may ONLY reference figure ids listed here. render.py takes
the caption and images from paper.json, never from Claude's text, so captions
shown to the reader are always the paper's own words.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
from html.parser import HTMLParser

from common import (CANDIDATES, PAPERS, http_get, strip_version, utf8_stdout, write_json, ARXIV_ID_RE,
                    OPENALEX_ID_RE)

BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption",
         "section", "table", "blockquote", "ul", "ol", "dd", "dt"}
SKIP = {"script", "style", "svg", "annotation", "annotation-xml", "button", "nav", "header",
        "footer", "noscript"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.math = 0

    def handle_starttag(self, tag, attrs):
        if self.math:
            if tag == "math":
                self.math += 1
            return
        if tag in SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "math":
            alt = dict(attrs).get("alttext", "")
            self.out.append(f" ${alt}$ " if alt else " ")
            self.math = 1
            return
        if tag in BLOCK:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" | ")

    def handle_startendtag(self, tag, attrs):
        if tag == "br" and not self.skip and not self.math:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if self.math:
            if tag == "math":
                self.math -= 1
            return
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if not self.skip and tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip and not self.math:
            self.out.append(data)


def to_text(fragment: str) -> str:
    p = _Text()
    p.feed(fragment)
    p.close()
    t = "".join(p.out)
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def inline_text(fragment: str) -> str:
    return re.sub(r"\s+", " ", to_text(fragment)).strip()


def balanced(html: str, start: int, tag: str) -> int:
    """Index just past the tag that opens at `start`, honouring nesting."""
    pat = re.compile(rf"<(/?){tag}\b[^>]*>", re.I)
    depth = 0
    for m in pat.finditer(html, start):
        depth += -1 if m.group(1) else 1
        if depth == 0:
            return m.end()
    return len(html)


def top_level(html: str, tag: str, cls_re: str, id_re: str = r"[^\"]*") -> list[tuple[int, int, str]]:
    """(start, end, id) of outermost <tag id=... class=...> blocks matching cls_re."""
    out, pos = [], 0
    opener = re.compile(rf"<{tag}\b(?=[^>]*\bid=\"({id_re})\")(?=[^>]*\bclass=\"([^\"]*)\")[^>]*>", re.I)
    while True:
        m = opener.search(html, pos)
        if not m:
            return out
        if re.search(cls_re, m.group(2)):
            end = balanced(html, m.start(), tag)
            out.append((m.start(), end, m.group(1)))
            pos = end
        else:
            pos = m.end()


def resolve(src: str, base: str) -> str:
    return urllib.parse.urljoin(base.rstrip("/"), src)


def parse_figure(chunk: str, fid: str, base: str) -> dict | None:
    caps = re.findall(r"<figcaption\b[^>]*>(.*?)</figcaption>", chunk, re.S | re.I)
    cap_html = next((c for c in caps if re.search(r"ltx_tag_figure", c)), caps[-1] if caps else "")
    label, caption = "", inline_text(cap_html)
    tag = re.search(r"<span class=\"ltx_tag ltx_tag_figure\">(.*?)</span>", cap_html, re.S)
    if tag:
        label = inline_text(tag.group(1)).rstrip(":. ").strip()
        caption = re.sub(r"^[:.]\s*", "", inline_text(cap_html[tag.end():]))
    images = []
    for m in re.finditer(r"<(?:img\b[^>]*\bsrc|object\b[^>]*\bdata)=\"([^\"]+)\"[^>]*>", chunk, re.I):
        images.append({"kind": "img", "url": resolve(m.group(1), base)})
    if not images:  # TikZ / pgfplots figures are emitted as inline SVG
        pos = 0
        while (m := re.search(r"<svg\b", chunk[pos:], re.I)):
            s = pos + m.start()
            e = balanced(chunk, s, "svg")
            images.append({"kind": "svg", "svg": chunk[s:e]})
            pos = e
    if not images and not caption:
        return None
    return {"id": fid, "label": label or fid, "caption": caption, "images": images}


def extract(html: str, url: str) -> dict:
    title_m = re.search(r"<h1 class=\"ltx_title ltx_title_document\"[^>]*>(.*?)</h1>", html, re.S)
    abs_m = re.search(r"<div class=\"ltx_abstract\"", html)
    abstract = ""
    if abs_m:
        frag = html[abs_m.start():balanced(html, abs_m.start(), "div")]
        abstract = re.sub(r"^Abstract\s*", "", to_text(frag))

    # Authors and affiliations as printed (layouts vary too much to parse into fields).
    authors_block = ""
    au_m = re.search(r"<div class=\"ltx_authors\"", html)
    if au_m:
        frag = html[au_m.start():balanced(html, au_m.start(), "div")]
        authors_block = re.sub(r"\s+", " ", re.sub(r"Affiliation:\s*", "", to_text(frag))).strip()[:2500]

    figures = []
    for s, e, fid in top_level(html, "figure", r"\bltx_figure\b(?!_panel)"):
        f = parse_figure(html[s:e], fid, url)
        if f:
            figures.append(f)
    fig_by_id = {f["id"]: f for f in figures}

    sections = []
    for s, e, sid in top_level(html, "section", r"\bltx_(section|appendix)\b"):
        chunk = html[s:e]
        h = re.search(r"<h[1-6][^>]*>(.*?)</h[1-6]>", chunk, re.S)
        title = inline_text(h.group(1)) if h else sid
        # replace figures with a one-line pointer so text reads naturally
        def fig_ref(m):
            fm = re.search(r"id=\"([^\"]+)\"", m.group(0))
            f = fig_by_id.get(fm.group(1)) if fm else None
            return f"<p>[{f['label']} ({f['id']}): {f['caption']}]</p>" if f else ""
        body = chunk[h.end():] if h else chunk
        fig_spans = top_level(body, "figure", r"\bltx_figure\b(?!_panel)")
        for fs, fe, _ in reversed(fig_spans):
            body = body[:fs] + fig_ref(re.match(r"<figure[^>]*>", body[fs:])) + body[fe:]
        sections.append({"id": sid, "title": title, "text": to_text(body)})

    return {"title": inline_text(title_m.group(1)) if title_m else "", "abstract": abstract,
            "authors_block": authors_block, "sections": sections, "figures": figures}


def fetch_paper(aid: str) -> dict:
    aid = strip_version(aid)
    if OPENALEX_ID_RE.match(aid):
        return fetch_openalex(aid)
    if not ARXIV_ID_RE.match(aid):
        raise SystemExit(f"not an arXiv or OpenAlex id: {aid}")
    d = PAPERS / aid
    d.mkdir(parents=True, exist_ok=True)
    src = d / "source.html"
    url = f"https://arxiv.org/html/{aid}"
    if src.exists():
        html = src.read_text(encoding="utf-8")
        url = (d / "source.url").read_text(encoding="utf-8").strip()
    else:
        try:
            url, body = http_get(url, timeout=90)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return pdf_only(aid, d)
            raise
        html = body.decode("utf-8", "replace")
        src.write_text(html, encoding="utf-8")
        (d / "source.url").write_text(url, encoding="utf-8")
    rec = {"id": aid, "html_available": True, "html_url": url, **extract(html, url)}
    write_json(d / "paper.json", rec)
    return rec


def candidate_info(aid: str) -> dict:
    """Title and abstract from the newest candidate list that has this paper ({} if none)."""
    for f in sorted(CANDIDATES.glob("*.json"), reverse=True)[:10]:
        try:
            for c in json.loads(f.read_text(encoding="utf-8")).get("candidates", []):
                if c.get("id") == aid:
                    return c
        except (OSError, ValueError):
            continue
    try:  # not in a recent list (e.g. a friend's guide): ask the arXiv API
        _, body = http_get(f"https://export.arxiv.org/api/query?id_list={aid}", timeout=60, retries=3,
                           rate_limit_wait=20)
        xml = body.decode("utf-8", "replace")
        entry = xml[xml.find("<entry>"):]
        get = lambda tag: re.sub(r"\s+", " ", html_lib.unescape(
            (re.search(rf"<{tag}>(.*?)</{tag}>", entry, re.S) or [None, ""])[1])).strip()
        return {"title": get("title"), "abstract": get("summary")} if "<entry>" in xml else {}
    except Exception as ex:
        print(f"note: no arXiv metadata for {aid} ({ex})", file=sys.stderr)
        return {}


def pdf_text(aid: str, d) -> str:
    """The paper's text from its arXiv PDF via pdftotext (poppler), or "" if that isn't
    installed or fails. The PDF is deleted afterwards; the text is kept in paper.json."""
    exe = shutil.which("pdftotext")
    if not exe:
        return ""
    pdf = d / "source.pdf"
    try:
        _, body = http_get(f"https://arxiv.org/pdf/{aid}", timeout=180)
        pdf.write_bytes(body)
        out = subprocess.run([exe, "-enc", "UTF-8", "-nopgbrk", str(pdf), "-"], capture_output=True, timeout=180)
        text = out.stdout.decode("utf-8", "replace") if out.returncode == 0 else ""
    except Exception as ex:  # a failed PDF only means "abstract only", never a failed run
        print(f"note: couldn't extract text from the PDF of {aid} ({ex})", file=sys.stderr)
        text = ""
    finally:
        pdf.unlink(missing_ok=True)
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def pdf_only(aid: str, d) -> dict:
    """A paper with no arXiv HTML yet: text from the PDF when pdftotext is available, else
    just the abstract from the candidate list. Never any figures."""
    c = candidate_info(aid)
    text = pdf_text(aid, d)
    rec = {"id": aid, "html_available": False, "html_url": None, "pdf_text": bool(text),
           "title": c.get("title", ""), "abstract": c.get("abstract", ""), "figures": [],
           "sections": [{"id": "pdf", "title": "Full text extracted from the PDF (no section split; "
                                               "tables and equations may be garbled)", "text": text}] if text else []}
    write_json(d / "paper.json", rec)
    return rec


def fetch_openalex(wid: str) -> dict:
    """A paper that isn't on arXiv: no HTML to extract, so record where to read it."""
    import metadata
    w = metadata.work(wid)
    sig = metadata.openalex_signals(w)
    rec = {"id": wid, "html_available": False, "html_url": None, "title": w.get("title") or "",
           "abstract": metadata.abstract_text(w.get("abstract_inverted_index")), "sections": [],
           "figures": [], "read_url": sig["oa_url"] if sig["open_access"] else "",
           "landing_url": sig["venue"].get("url") or sig["doi"], "venue": sig["venue"].get("name", ""),
           "labs": [l["name"] for l in sig["labs"]]}
    (PAPERS / wid).mkdir(parents=True, exist_ok=True)
    write_json(PAPERS / wid / "paper.json", rec)
    return rec


def write_txt(rec: dict) -> list[tuple[int, dict]]:
    lines = [f"# {rec['title']}", f"arXiv:{rec['id']}  {rec.get('html_url') or ''}", ""]
    if rec.get("authors_block"):
        lines += ["## Authors and affiliations (as printed)", rec["authors_block"], ""]
    if rec["abstract"]:
        lines += ["## Abstract", rec["abstract"], ""]
    starts = []
    for s in rec["sections"]:
        starts.append((len(lines) + 1, s))
        lines += [f"## [{s['id']}] {s['title']}", s["text"], ""]
    lines += ["## FIGURES (id | label | verbatim caption)"]
    for f in rec["figures"]:
        kinds = ",".join(i["kind"] for i in f["images"]) or "none"
        lines.append(f"{f['id']} | {f['label']} | [{kinds} x{len(f['images'])}] {f['caption']}")
    text = "\n".join(lines)
    (PAPERS / rec["id"] / "paper.txt").write_text(text, encoding="utf-8")
    # real line numbers (section text contains newlines)
    real = []
    for i, row in enumerate(text.split("\n"), 1):
        if row.startswith("## ["):
            real.append(i)
    return list(zip(real, rec["sections"]))


def main() -> None:
    utf8_stdout()
    ids = sys.argv[1:]
    if not ids:
        raise SystemExit(__doc__)
    for aid in ids:
        rec = fetch_paper(aid)
        if OPENALEX_ID_RE.match(rec["id"]):
            print(f"== {rec['id']}: {rec['title']}  (not on arXiv; {rec['venue'] or 'venue unknown'})")
            if rec["labs"]:
                print(f"   labs (OpenAlex): {'; '.join(rec['labs'])}")
            if rec["read_url"]:
                print(f"   open access: read {rec['read_url']} with WebFetch. No figures available.")
            else:
                print(f"   not open access: write it from the abstract below (say so in caveats); "
                      f"publisher page {rec['landing_url']}. No figures available.")
            print(f"   abstract: {rec['abstract']}\n")
            continue
        if not rec["html_available"] and not rec["sections"]:
            why = ("pdftotext isn't installed (Debian/Ubuntu: sudo apt install poppler-utils; "
                   "macOS: brew install poppler)" if not shutil.which("pdftotext") else "its PDF text couldn't be extracted")
            print(f"== {rec['id']}: {rec['title'] or '(title unknown)'}\n"
                  f"   NO FULL TEXT: arXiv has no HTML version yet and {why}. Only the abstract is available.\n"
                  f"   Prefer replacing this paper with the next-best candidate. If you keep it, write it from the\n"
                  f"   abstract alone and say so in caveats. Don't WebFetch the PDF: arXiv PDFs are often over\n"
                  f"   WebFetch's 10 MB limit. No figures available.\n"
                  f"   abstract: {rec['abstract'] or '(not in the candidate list: WebFetch https://arxiv.org/abs/' + rec['id'] + ')'}\n")
            continue
        starts = write_txt(rec)
        total = sum(len(s["text"]) for s in rec["sections"])
        print(f"== {rec['id']}: {rec['title']}")
        if not rec["html_available"]:
            print("   no arXiv HTML version yet: text extracted from the PDF. No figures available; "
                  "check numbers carefully, tables may be garbled.")
        print(f"   text: {PAPERS / rec['id'] / 'paper.txt'}  ({total:,} chars)")
        if rec.get("authors_block"):
            ab = rec["authors_block"]
            print(f"   authors/affiliations: {ab[:600]}{'…' if len(ab) > 600 else ''}")
        for line, s in starts:
            print(f"   line {line:>5}  [{s['id']}] {s['title']}  ({len(s['text']):,} chars)")
        print(f"   figures ({len(rec['figures'])}):")
        for f in rec["figures"]:
            kinds = ",".join(i["kind"] for i in f["images"]) or "none"
            print(f"   - {f['id']} | {f['label']} | {kinds} x{len(f['images'])} | {f['caption']}")
        print()


if __name__ == "__main__":
    main()
