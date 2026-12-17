"""Read profile.md as structured fields (for the web form) and write it back.

Saving from the form rewrites the settings block and the Interests, Exclude,
Watchlist and "significant" sections; the intro text, any sections you added
yourself, and Learned preferences (unless edited) are kept as they were.
Every save keeps the previous file in data/profile-history/.
"""
from __future__ import annotations

import datetime as dt
import re

from common import DATA, PROFILE, _parse_scalar, load_profile

HISTORY = DATA / "profile-history"
KEEP_HISTORY = 50
CONFIG_ORDER = ["papers_per_issue", "depth", "lookback_days", "max_candidates_for_review",
                "hf_min_upvotes", "arxiv_categories", "server_port"]
CONFIG_COMMENTS = {
    "papers_per_issue": "5-8 recommended",
    "depth": "skim | medium | deep",
    "lookback_days": "submission window (arXiv announces 1-3 days late); widens if you skip days",
    "max_candidates_for_review": "how many pre-filtered papers Claude reads abstracts for",
    "hf_min_upvotes": "Hugging Face papers above this always make the candidate pool",
}
WEIGHTS = ("high", "medium", "low")
CAT_RE = re.compile(r"^[a-z\-]+(\.[A-Za-z\-]+)?$")


def _csv(v: str) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()]


def split_doc(raw: str) -> tuple[list[tuple[str, str]], str, list[tuple[str, str]]]:
    """-> (frontmatter [(key, raw_value)], preamble, [(section title, content)])."""
    fm: list[tuple[str, str]] = []
    body = raw
    m = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*\n", raw, re.S)
    if m:
        body = raw[m.end():]
        for line in m.group(1).splitlines():
            s = line.split(" #", 1)[0].rstrip()
            if ":" in s and not s.lstrip().startswith("#"):
                k, v = s.split(":", 1)
                fm.append((k.strip(), v.strip()))
    parts = re.split(r"(?m)^## (?!#)(.*)$", body)
    preamble = parts[0]
    sections = [(parts[i].strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    return fm, preamble, sections


def kind(title: str) -> str:
    t = title.lower()
    for k in ("interests", "exclude", "watchlist", "learned"):
        if t.startswith(k):
            return k
    if "significant" in t:
        return "significance"
    return "other"


def parse_struct(raw: str) -> dict:
    fm, _, sections = split_doc(raw)
    config = {k: _parse_scalar(v) for k, v in fm}
    out = {"config": config, "topics": [], "exclude": [], "authors": [], "labs": [], "venues": [],
           "significance": [], "learned": ""}
    for title, content in sections:
        k = kind(title)
        if k == "interests":
            for block in re.split(r"(?m)^### ", content)[1:]:
                head, _, rest = block.partition("\n")
                hm = re.match(r"(.*?)\s*(?:\(weight:\s*(\w+)\))?\s*$", head.strip())
                topic = {"name": hm.group(1).strip(), "weight": (hm.group(2) or "medium").lower(),
                         "keywords": [], "notes": ""}
                notes = []
                for line in rest.splitlines():
                    km = re.match(r"^\s*keywords\s*:\s*(.*)$", line, re.I)
                    if km:
                        topic["keywords"] += _csv(km.group(1))
                    elif line.strip():
                        notes.append(re.sub(r"^\s*notes?\s*:\s*", "", line.strip(), flags=re.I))
                topic["notes"] = " ".join(notes)
                out["topics"].append(topic)
        elif k == "exclude":
            for line in content.splitlines():
                km = re.match(r"^\s*keywords\s*:\s*(.*)$", line, re.I)
                if km:
                    out["exclude"] += _csv(km.group(1))
        elif k == "watchlist":
            for line in content.splitlines():
                km = re.match(r"^\s*(authors|labs|venues)\s*:\s*(.*)$", line, re.I)
                if km:
                    out[km.group(1).lower()] += _csv(km.group(2))
        elif k == "significance":
            out["significance"] = [re.sub(r"^[-*]\s*", "", l.strip()) for l in content.splitlines()
                                   if l.strip().startswith(("-", "*"))]
        elif k == "learned":
            out["learned"] = content.strip("\n")
    return out


def validate_config(c: dict) -> list[str]:
    errs = []
    def intin(key, lo, hi):
        v = c.get(key)
        if not isinstance(v, int) or not lo <= v <= hi:
            errs.append(f"{key} must be a whole number from {lo} to {hi}")
    intin("papers_per_issue", 1, 15)
    intin("lookback_days", 1, 14)
    intin("max_candidates_for_review", 10, 200)
    intin("hf_min_upvotes", 0, 10000)
    intin("server_port", 1024, 65535)
    if c.get("depth") not in ("skim", "medium", "deep"):
        errs.append("depth must be skim, medium or deep")
    cats = c.get("arxiv_categories")
    if not isinstance(cats, list) or not cats or not all(isinstance(x, str) and CAT_RE.match(x) for x in cats):
        errs.append("arxiv_categories must be a list like cs.LG, cs.RO")
    return errs


def check_raw(raw: str) -> tuple[list[str], list[str]]:
    """(errors, warnings) for a whole profile.md text."""
    errs, warns = [], []
    if not re.match(r"^---\s*\n.*?\n---\s*\n", raw, re.S):
        errs.append("the settings block between the --- lines at the top is missing or broken")
        return errs, warns
    tmp = parse_struct(raw)
    errs += validate_config({**load_defaults(), **tmp["config"]})
    if not tmp["topics"]:
        warns.append("no topics found under ## Interests (format: ### Name (weight: high) + a keywords: line)")
    for t in tmp["topics"]:
        if not t["keywords"]:
            warns.append(f"topic '{t['name']}' has no keywords line, so the pre-filter can't match it")
        if t["weight"] not in WEIGHTS:
            warns.append(f"topic '{t['name']}' has weight '{t['weight']}' (use high, medium or low)")
    return errs, warns


def load_defaults() -> dict:
    return {"papers_per_issue": 6, "depth": "medium", "lookback_days": 4, "max_candidates_for_review": 60,
            "hf_min_upvotes": 10, "arxiv_categories": ["cs.LG"], "server_port": 8787}


def fmt_value(v) -> str:
    if isinstance(v, list):
        return "[" + ", ".join(str(x) for x in v) + "]"
    return str(v)


def render_struct(s: dict, raw: str) -> str:
    fm, preamble, sections = split_doc(raw)
    cfg = s["config"]
    keys = CONFIG_ORDER + [k for k, _ in fm if k not in CONFIG_ORDER] + [k for k in cfg if k not in CONFIG_ORDER and k not in dict(fm)]
    lines = ["---", "# ---- Issue settings (override per run: /daily-paper --papers 8 --depth deep) ----"]
    for k in keys:
        if k not in cfg:
            continue
        line = f"{k}: {fmt_value(cfg[k])}"
        if k in CONFIG_COMMENTS:
            line = f"{line:<31}# {CONFIG_COMMENTS[k]}"
        lines.append(line)
    lines.append("---")

    def interests():
        out = ["", ""]
        for t in s["topics"]:
            out.append(f"### {t['name'].strip()} (weight: {t['weight']})")
            out.append("keywords: " + ", ".join(k.strip() for k in t["keywords"] if k.strip()))
            if t.get("notes", "").strip():
                out.append("Notes: " + t["notes"].strip())
            out.append("")
        return "\n".join(out) + "\n"
    made = {
        "interests": interests(),
        "exclude": "keywords: " + ", ".join(s["exclude"]) + "\n\n",
        "watchlist": "authors: " + ", ".join(s["authors"]) + "\nlabs: " + ", ".join(s["labs"])
                     + "\nvenues: " + ", ".join(s.get("venues") or []) + "\n\n",
        "significance": "".join(f"- {x}\n" for x in s["significance"] if x.strip()) + "\n",
    }
    if s.get("learned") is not None:
        made["learned"] = s["learned"].strip("\n") + "\n"
    titles = {"interests": "Interests", "exclude": "Exclude", "watchlist": "Watchlist",
              "significance": 'What "significant" means to me', "learned": "Learned preferences"}
    out_sections, seen = [], set()
    for title, content in sections:
        k = kind(title)
        if k in made and k not in seen:
            seen.add(k)
            out_sections.append((title, "\n" + made[k].lstrip("\n") if k != "interests" else made[k]))
        else:
            out_sections.append((title, content))
    for k in ("interests", "exclude", "watchlist", "significance", "learned"):
        if k in made and k not in seen:
            out_sections.append((titles[k], "\n" + made[k]))
    body = preamble + "".join(f"## {t}{c}" for t, c in out_sections)
    return "\n".join(lines) + "\n" + body


def save(raw: str) -> None:
    HISTORY.mkdir(parents=True, exist_ok=True)
    if PROFILE.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        (HISTORY / f"profile-{stamp}.md").write_text(PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
        old = sorted(HISTORY.glob("profile-*.md"))
        for p in old[:-KEEP_HISTORY]:
            p.unlink()
    tmp = PROFILE.with_suffix(".md.tmp")
    tmp.write_text(raw, encoding="utf-8")
    tmp.replace(PROFILE)


def version(raw: str | None = None) -> str:
    """A string that changes whenever profile.md's text does. (Not the file's mtime in
    nanoseconds: that's larger than JavaScript numbers hold exactly, so the browser
    rounded it and every save looked like a conflict.)"""
    import hashlib
    if raw is None:
        raw = PROFILE.read_text(encoding="utf-8")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def get() -> dict:
    raw = PROFILE.read_text(encoding="utf-8")
    errs, warns = check_raw(raw)
    return {"raw": raw, "version": version(raw), "struct": parse_struct(raw),
            "errors": errs, "warnings": warns}
