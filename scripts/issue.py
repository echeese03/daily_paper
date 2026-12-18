"""Build an issue one paper at a time (so each paper's cost shows up separately in usage).

  python scripts/issue.py new <date>                     start a new issue; prints its KEY
  python scripts/issue.py new <date> --guide <id>        start an issue built from a friend's guide
                                                         (always a fresh slot; see share.py)
  python scripts/issue.py add-paper <key> <paper.json>   add or replace one paper entry (validated now)
  python scripts/issue.py set-note <key> <note.txt>      set the editor's note
  python scripts/issue.py show <key>                     list what's in the issue so far

The key is the date for the first issue of a day and <date>-2, <date>-3 … for later
ones, so a second run on the same day never overwrites the first issue.
  python scripts/issue.py cleanup                         delete the temp files in data/tmp/

The paper file holds one paper object (see SKILL.md step 6). Validation checks
required fields and that every figure id exists in data/papers/<id>/paper.json with
an image, so mistakes surface while that paper is still in context.
"""
from __future__ import annotations

import json
import sys

from common import (DATA, DATE_RE, ISSUE_JSON, PAPERS, is_published, issue_key, now_iso, ordinal, read_json,
                    split_issue, strip_version, utf8_stdout, write_json)

REQUIRED = ["id", "tldr", "summary", "key_results", "why_you", "why_future"]


def load(key: str) -> dict:
    try:
        date, n = split_issue(key)
    except ValueError as e:
        raise SystemExit(str(e))
    path = ISSUE_JSON / f"{key}.json"
    if not path.exists():
        raise SystemExit(f"no issue {key}; start one with: python scripts/issue.py new {date}")
    return read_json(path, None)


def new_issue(date: str) -> tuple[str, str]:
    """Next free slot for `date`. A half-built issue (from a run that stopped before
    rendering) is reused instead of leaving it behind."""
    if not DATE_RE.match(date):
        raise SystemExit("date must be YYYY-MM-DD")
    n = 1
    while (ISSUE_JSON / f"{issue_key(date, n + 1)}.json").exists():
        n += 1
    key = issue_key(date, n)
    note = ""
    if (ISSUE_JSON / f"{key}.json").exists():
        if is_published(key) or read_json(ISSUE_JSON / f"{key}.json", {}).get("imported_at"):
            # never reuse a shared issue, even an unfinished one: it is its own thing
            n += 1
            key = issue_key(date, n)
            note = f" (the {ordinal(n)} issue today; earlier issues stay as they are)"
        else:
            note = " (reusing an unfinished issue from an earlier run)"
    write_json(ISSUE_JSON / f"{key}.json", {"date": date, "edition": n, "editors_note": "", "papers": []})
    return key, note


def new_shared_issue(date: str, guide_id: str) -> str:
    """A new, separate issue for a friend's guide. Always the next unused slot for
    `date`: never reuses an unfinished issue, which may belong to a run in progress."""
    import share
    if not DATE_RE.match(date):
        raise SystemExit("date must be YYYY-MM-DD")
    g = share.load(guide_id)
    n = 1
    while (ISSUE_JSON / f"{issue_key(date, n)}.json").exists():
        n += 1
    key = issue_key(date, n)
    write_json(ISSUE_JSON / f"{key}.json", {
        "date": date, "edition": n, "editors_note": "", "papers": [], "guide": guide_id,
        "shared_by": g.get("shared_by", ""), "shared_from_date": g.get("date", ""), "imported_at": now_iso()})
    return key


def validate(p: dict) -> list[str]:
    errs = [f"missing {k}" for k in REQUIRED if not p.get(k)]
    if p.get("key_results") is not None and not isinstance(p["key_results"], list):
        errs.append("key_results must be a list")
    labs = p.get("labs")
    if labs is not None and (not isinstance(labs, list) or len(labs) > 3
                             or not all(isinstance(l, str) or (isinstance(l, dict) and l.get("name")) for l in labs)):
        errs.append('labs must be a list of 1-3 names (or {"name", "url"} objects)')
    figs = p.get("figures") or []
    if figs:
        rec = read_json(PAPERS / p["id"] / "paper.json", None)
        if rec is None:
            errs.append(f"figures given but data/papers/{p['id']}/paper.json is missing (run paper.py)")
        else:
            known = {f["id"]: f for f in rec.get("figures", [])}
            for ref in figs:
                fid = ref.get("id") if isinstance(ref, dict) else str(ref)
                if fid not in known:
                    errs.append(f"figure {fid!r} not in paper (valid: {', '.join(known) or 'none'})")
                elif not known[fid]["images"]:
                    errs.append(f"figure {fid} has no image; pick another or drop it")
    return errs


def main() -> None:
    utf8_stdout()
    if len(sys.argv) < 2 or (sys.argv[1] != "cleanup" and len(sys.argv) < 3):
        raise SystemExit(__doc__)
    if sys.argv[1:2] == ["cleanup"]:
        tmp = DATA / "tmp"
        n = 0
        for f in tmp.glob("*") if tmp.exists() else []:
            if f.is_file():
                f.unlink()
                n += 1
        print(f"removed {n} temp file(s)")
        return
    cmd, key = sys.argv[1], sys.argv[2]
    if cmd == "new" and "--guide" in sys.argv:
        key = new_shared_issue(key, sys.argv[sys.argv.index("--guide") + 1])
        print(f"ISSUE KEY: {key} (a new, separate issue for the shared guide)")
        print(f"Use {key} for issue.py add-paper / set-note / show and for render.py.")
        return
    if cmd == "new":
        key, note = new_issue(key)
        print(f"ISSUE KEY: {key}{note}")
        print(f"Use {key} for issue.py add-paper / set-note / show and for render.py.")
        return
    issue = load(key)
    if cmd == "add-paper":
        with open(sys.argv[3], encoding="utf-8") as f:
            p = json.load(f)
        p["id"] = strip_version(str(p.get("id", "")))
        errs = validate(p)
        if errs:
            raise SystemExit(f"not added, fix these: {'; '.join(errs)}")
        papers = [x for x in issue["papers"] if x["id"] != p["id"]]
        replaced = len(papers) != len(issue["papers"])
        pos = next((i for i, x in enumerate(issue["papers"]) if x["id"] == p["id"]), len(papers))
        papers.insert(pos, p)
        issue["papers"] = papers
        write_json(ISSUE_JSON / f"{key}.json", issue)
        print(f"{'replaced' if replaced else 'added'} {p['id']} as paper #{pos + 1} of {len(papers)}")
    elif cmd == "set-note":
        with open(sys.argv[3], encoding="utf-8") as f:
            issue["editors_note"] = f.read().strip()
        write_json(ISSUE_JSON / f"{key}.json", issue)
        print("editor's note set")
    elif cmd == "show":
        print(f"{key}: {len(issue['papers'])} papers; note: {'yes' if issue.get('editors_note') else 'no'}")
        for i, p in enumerate(issue["papers"], 1):
            print(f"  {i}. {p['id']}  {p.get('title', '')[:70]}  figs={len(p.get('figures') or [])}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
