"""Feedback store: ratings, comments and questions from the HTML page, the Markdown
copies, or chat, plus Claude's responses.

  data/feedback.jsonl   one row per rating/comment (append-only)
  data/responses.jsonl  Claude's replies, keyed by feedback_id

An item is OPEN until it has a response. Every open item gets a response (empty
text is fine for a plain rating that only needs acknowledging).

Feedback on a shared issue (one built from a friend's guide, see share.py) is answered
like any other, but it never teaches: `stats` leaves it out, `pending` marks it, and
`respond` refuses profile changes recorded against it.

CLI:
  python scripts/feedback.py pending [--json]   sync Markdown ratings, list open items
  python scripts/feedback.py respond FILE.json  record replies: [{"feedback_id", "text", "changes": [...]}]
  python scripts/feedback.py add --issue D [--paper ID] [--rating N] [--text T]   (feedback given in chat)
  python scripts/feedback.py stats              rating averages by tag/topic, for learning
  python scripts/feedback.py sync               just import ratings typed into archive/*/daily-paper.md
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
import threading
from collections import defaultdict

from common import (ARCHIVE, PAPER_ID_RE, ISSUE_RE, FEEDBACK, issue_key, ISSUE_JSON, PAPERS, RESPONSES,
                    append_jsonl, now_iso, read_json, read_jsonl, strip_version, utf8_stdout)

MAX_TEXT = 4000
_lock = threading.Lock()
MD_MARK = re.compile(r"<!-- feedback paper=(\S+) -->(.*?)(?=<!-- /feedback -->)", re.S)


def new_id() -> str:
    return "fb-" + now_iso()[:19].replace("-", "").replace(":", "").replace("T", "-") + "-" + secrets.token_hex(2)


def add_item(issue: str, paper_id: str | None, rating: int | None, text: str | None,
             source: str = "web") -> dict:
    if not ISSUE_RE.match(issue or ""):
        raise ValueError("bad issue (YYYY-MM-DD or YYYY-MM-DD-N)")
    if paper_id:
        paper_id = strip_version(paper_id)
        if not PAPER_ID_RE.match(paper_id):
            raise ValueError("bad paper id")
    if rating is not None and (not isinstance(rating, int) or not 1 <= rating <= 5):
        raise ValueError("rating must be 1-5")
    text = (text or "").strip() or None
    if text and len(text) > MAX_TEXT:
        raise ValueError(f"text longer than {MAX_TEXT} chars")
    if rating is None and not text:
        raise ValueError("empty feedback")
    item = {"id": new_id(), "ts": now_iso(), "issue": issue, "paper_id": paper_id or None,
            "kind": "rating" if rating is not None and not text else "comment",
            "rating": rating, "text": text, "source": source}
    with _lock:
        append_jsonl(FEEDBACK, [item])
    return item


def load_all() -> list[dict]:
    """Feedback items, each with its latest response (or None) attached."""
    resp: dict[str, dict] = {}
    for r in read_jsonl(RESPONSES):
        resp[r["feedback_id"]] = r
    items = read_jsonl(FEEDBACK)
    shared: dict[str, bool] = {}
    for it in items:
        it["response"] = resp.get(it["id"])
        it["status"] = "answered" if it["response"] else "open"
        it["shared"] = shared.setdefault(it["issue"], is_shared(it["issue"]))
    return items


def for_issue(issue: str) -> list[dict]:
    return [it for it in load_all() if it["issue"] == issue]


def latest_ratings(items: list[dict]) -> dict[tuple[str, str], int]:
    out = {}
    for it in sorted(items, key=lambda x: x["ts"]):
        if it.get("rating") is not None and it.get("paper_id"):
            out[(it["issue"], it["paper_id"])] = it["rating"]
    return out


def paper_ratings() -> dict[str, int]:
    """Each paper's most recent rating (1-5), whichever issue it was rated in."""
    out = {}
    for it in sorted(read_jsonl(FEEDBACK), key=lambda x: x.get("ts", "")):
        if it.get("rating") is not None and it.get("paper_id"):
            out[it["paper_id"]] = it["rating"]
    return out


# ---------------------------------------------------------------- Markdown ratings

def sync_markdown() -> int:
    """Import ratings/notes typed into archive/*/daily-paper.md. Returns the number added."""
    existing = {(i["issue"], i["paper_id"], i.get("rating"), i.get("text"))
                for i in read_jsonl(FEEDBACK) if i.get("source") == "md"}
    added = 0
    for md in sorted(ARCHIVE.glob("*/daily-paper*.md")):
        m = re.match(r"^daily-paper(?:-(\d+))?\.md$", md.name)
        if not m:
            continue
        issue = issue_key(md.parent.name, int(m.group(1) or 1))
        if not ISSUE_RE.match(issue):
            continue
        for m in MD_MARK.finditer(md.read_text(encoding="utf-8")):
            pid = None if m.group(1) == "general" else m.group(1)
            block = m.group(2)
            r = re.search(r"rating \(1-5\):\*\*[ \t]*([1-5])\b", block, re.I)
            n = re.search(r"note:\*\*[ \t]*(.*)", block, re.I)
            rating = int(r.group(1)) if r else None
            note = (n.group(1).strip() if n else "") or None
            if rating is None and not note:
                continue
            if (issue, pid, rating, note) in existing:
                continue
            add_item(issue, pid, rating, note, source="md")
            existing.add((issue, pid, rating, note))
            added += 1
    return added


# ---------------------------------------------------------------- responses

def respond(rows: list[dict]) -> int:
    items = {i["id"]: i for i in read_jsonl(FEEDBACK)}
    out = []
    for r in rows:
        if r.get("feedback_id") not in items:
            raise SystemExit(f"unknown feedback_id: {r.get('feedback_id')}")
        it = items[r["feedback_id"]]
        if [c for c in r.get("changes", []) if c] and is_shared(it["issue"]):
            raise SystemExit(f"{it['id']} is on shared issue {it['issue']}: feedback there can't change the "
                             "profile. Undo any profile edit made for it, drop its \"changes\" and run again.")
        out.append({"feedback_id": r["feedback_id"], "ts": now_iso(),
                    "text": (r.get("text") or "").strip(),
                    "changes": [c for c in r.get("changes", []) if c],
                    "in_issue": None})
    append_jsonl(RESPONSES, out)
    return len(out)


def assign_mailbag(issue: str, assign: bool = True) -> list[dict]:
    """Replies to show in `issue`'s mailbag: those already assigned to it, plus any
    reply with text that hasn't appeared in an issue yet (assigned now)."""
    rows = read_jsonl(RESPONSES)
    changed = False
    for r in rows:
        if assign and r.get("in_issue") is None and (r.get("text") or r.get("changes")):
            r["in_issue"] = issue
            changed = True
    if changed:
        with _lock:
            RESPONSES.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                 encoding="utf-8")
    items = {i["id"]: i for i in read_jsonl(FEEDBACK)}
    latest: dict[str, dict] = {}
    for r in rows:
        latest[r["feedback_id"]] = r
    return [{"item": items[fid], "response": r} for fid, r in latest.items()
            if r.get("in_issue") == issue and fid in items and (r.get("text") or r.get("changes"))]


# ---------------------------------------------------------------- context for Claude

def is_shared(issue: str) -> bool:
    """Built from a friend's guide: its ratings and comments must not shape the profile."""
    return bool(read_json(ISSUE_JSON / f"{issue}.json", {}).get("imported_at"))


def issue_papers(issue: str) -> dict[str, dict]:
    data = read_json(ISSUE_JSON / f"{issue}.json", {})
    return {p["id"]: p for p in data.get("papers", [])}


def print_pending(as_json: bool) -> None:
    open_items = [i for i in load_all() if i["status"] == "open"]
    if as_json:
        print(json.dumps(open_items, indent=1, ensure_ascii=False))
        return
    if not open_items:
        print("No open feedback.")
        return
    cache: dict[str, dict] = {}
    comments = [i for i in open_items if i["kind"] == "comment"]
    ratings = [i for i in open_items if i["kind"] == "rating"]
    print(f"{len(comments)} open comment(s)/question(s), {len(ratings)} unacknowledged rating(s)\n")
    for it in comments + ratings:
        papers = cache.setdefault(it["issue"], issue_papers(it["issue"]))
        p = papers.get(it["paper_id"] or "", {})
        where = f"paper {it['paper_id']}: {p.get('title', '?')}" if it["paper_id"] else "the issue as a whole"
        print(f"- {it['id']}  [{it['issue']}, {it['source']}] on {where}")
        if it["shared"]:
            print("    SHARED ISSUE (built from a friend's guide): reply to it, but don't learn from it."
                  " No profile or Learned preferences changes.")
        if it.get("rating") is not None:
            print(f"    rating: {it['rating']}/5")
        if it.get("text"):
            print(f"    text: {it['text']}")
        if p:
            print(f"    tags: {', '.join(p.get('tags', []))} | tldr: {p.get('tldr', '')}")
            txt = PAPERS / it["paper_id"] / "paper.txt"
            if txt.exists():
                print(f"    full text: {txt}")
        print()


def print_stats() -> None:
    all_items = load_all()
    items = [i for i in all_items if not i["shared"]]  # shared issues never shape the profile
    ratings = latest_ratings(items)
    by_tag: dict[str, list[int]] = defaultdict(list)
    by_topic: dict[str, list[int]] = defaultdict(list)
    for (issue, pid), r in ratings.items():
        p = issue_papers(issue).get(pid, {})
        for t in p.get("tags", []):
            by_tag[t].append(r)
        for t in p.get("topics", []):
            by_topic[t].append(r)
    def show(name, d):
        print(f"{name}:")
        for k, v in sorted(d.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
            print(f"  {sum(v) / len(v):.2f}  (n={len(v)})  {k}")
    print(f"{len(ratings)} rated papers, {sum(1 for i in items if i.get('text'))} written notes"
          f" (feedback on {len({i['issue'] for i in all_items if i['shared']})} shared issue(s) left out)\n")
    show("By topic", by_topic)
    show("By tag", by_tag)


def main() -> None:
    utf8_stdout()
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pending"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("respond"); p.add_argument("file")
    p = sub.add_parser("add")
    p.add_argument("--issue", required=True); p.add_argument("--paper")
    p.add_argument("--rating", type=int); p.add_argument("--text")
    sub.add_parser("stats"); sub.add_parser("sync")
    a = ap.parse_args()
    if a.cmd in ("pending", "sync"):
        n = sync_markdown()
        if n or a.cmd == "sync":
            print(f"Imported {n} rating(s)/note(s) from archive/*/daily-paper.md\n", file=sys.stderr)
        if a.cmd == "pending":
            print_pending(a.json)
    elif a.cmd == "respond":
        with open(a.file, encoding="utf-8") as f:
            rows = json.load(f)
        print(f"Recorded {respond(rows)} response(s).")
    elif a.cmd == "add":
        it = add_item(a.issue, a.paper, a.rating, a.text, source="chat")
        print(json.dumps(it, ensure_ascii=False))
    elif a.cmd == "stats":
        print_stats()


if __name__ == "__main__":
    main()
