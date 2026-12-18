"""Usage logging: how much Claude usage each /daily-paper run takes, and where it goes.

How it works: the skill runs `python scripts/usage.py mark <phase> ...` at each
step. Those commands do nothing except appear in Claude Code's own log of the
session (the transcript for terminal runs, the stream-json output for runs started
from the web page). This script reads that log, splits it at the marks, and adds
up the token usage that Claude Code recorded for every API call, priced with
scripts/pricing.json (API-equivalent list prices).

  python scripts/usage.py mark start --mode full|respond|import
  python scripts/usage.py mark <fetch|rank|paper|feedback|editorial|render> [--paper ID] [--item FB_ID]
  python scripts/usage.py report               report on this session's latest run (terminal)
  python scripts/usage.py report --stream FILE report on a saved stream-json log (web runs)
  python scripts/usage.py list                 recent reports

Reports go to archive/<date>/usage-<HHMMSS>-<mode>.json and .md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from common import (ARCHIVE, CANDIDATES, ISSUE_JSON, PRICING, read_json, utf8_stdout,
                    write_json)

# A mark is its own command: at the start of the command line or after && ; ||
MARK_RE = re.compile(r"(?:^|&&|;|\|\||\n)\s*(?:cd [^&;\n]+&&\s*)?python3?(?:\.exe)?\s+(?:-\w+\s+)*"
                     r"scripts[/\\]usage\.py\s+mark\s+([A-Za-z][\w-]*)([^&;|\n]*)")
OPT_RE = re.compile(r"--(mode|paper|item)\s+([\w.-]+)")
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?^\s*\2\s*$", re.S | re.M)
QUOTED_RE = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'", re.S)
RENDER_RE = re.compile(r"render\.py\s+(\d{4}-\d{2}-\d{2}(?:-\d+)?)\b")
PHASE_ORDER = ["setup", "feedback", "fetch", "rank", "paper", "editorial", "render", "report", "other"]


# ---------------------------------------------------------------- pricing

_pricing = None


def price_for(model: str) -> dict | None:
    global _pricing
    if _pricing is None:
        _pricing = read_json(PRICING, {"models": {}, "family_fallback": {}})
    m = re.sub(r"-\d{8}$", "", model or "")
    if m in _pricing["models"]:
        return _pricing["models"][m]
    for fam, target in _pricing.get("family_fallback", {}).items():
        if fam in m:
            return _pricing["models"].get(target)
    return None


def token_parts(u: dict) -> dict:
    cc = u.get("cache_creation") or {}
    w5 = cc.get("ephemeral_5m_input_tokens")
    w1 = cc.get("ephemeral_1h_input_tokens")
    if w5 is None and w1 is None:
        w5, w1 = u.get("cache_creation_input_tokens", 0), 0
    return {"input": u.get("input_tokens", 0) or 0,
            "cache_write_5m": w5 or 0, "cache_write_1h": w1 or 0,
            "cache_read": u.get("cache_read_input_tokens", 0) or 0,
            "output": u.get("output_tokens", 0) or 0,
            "thinking": ((u.get("output_tokens_details") or {}).get("thinking_tokens", 0) or 0)}


def cost_of(model: str, t: dict) -> float | None:
    p = price_for(model)
    if not p:
        return None
    return (t["input"] * p["input"] + t["cache_write_5m"] * p["cache_write_5m"]
            + t["cache_write_1h"] * p["cache_write_1h"] + t["cache_read"] * p["cache_read"]
            + t["output"] * p["output"]) / 1e6


# ---------------------------------------------------------------- log parsing

def find_transcript(session_id: str) -> Path | None:
    base = Path.home() / ".claude" / "projects"
    hits = sorted(base.glob(f"*/{session_id}.jsonl"), key=lambda p: p.stat().st_mtime)
    return hits[-1] if hits else None


def parse_log(lines) -> dict:
    """Collect API calls (deduplicated by message id), tool results and the final
    result event from a transcript or stream-json log."""
    calls: list[dict] = []
    by_id: dict[str, dict] = {}
    results: dict[str, dict] = {}
    final = None
    effort = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = d.get("type")
        if t == "result":
            final = d
            continue
        m = d.get("message")
        if not isinstance(m, dict):
            continue
        if t == "assistant" and m.get("id"):
            effort = d.get("effort") or effort
            c = by_id.get(m["id"])
            if c is None:
                c = {"id": m["id"], "ts": d.get("timestamp"), "model": m.get("model", ""),
                     "usage": {}, "blocks": [], "sidechain": bool(d.get("isSidechain"))}
                by_id[m["id"]] = c
                calls.append(c)
            if m.get("usage"):
                c["usage"] = m["usage"]  # later lines of the same message carry the final usage
            for b in m.get("content") or []:
                if isinstance(b, dict) and b.get("type") in ("tool_use", "text"):
                    c["blocks"].append(b)
        elif t == "user":
            content_list = m.get("content") if isinstance(m.get("content"), list) else []
            for b in content_list:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    content = b.get("content")
                    if isinstance(content, list):
                        chars = sum(len(x.get("text", "")) for x in content if isinstance(x, dict))
                    else:
                        chars = len(str(content or ""))
                    results[b.get("tool_use_id")] = {"chars": chars, "error": bool(b.get("is_error"))}
    return {"calls": calls, "results": results, "final": final, "effort": effort}


def marks_in(call: dict) -> list[tuple[str, dict]]:
    out = []
    for b in call["blocks"]:
        if b.get("type") == "tool_use" and b.get("name") == "Bash":
            cmd = str((b.get("input") or {}).get("command", ""))
            cmd = HEREDOC_RE.sub("", cmd)          # ignore text inside heredocs
            cmd = QUOTED_RE.sub('""', cmd)         # ... and inside quoted strings
            for m in MARK_RE.finditer(cmd):
                opts = dict(OPT_RE.findall(m.group(2)))
                out.append((m.group(1).lower(), opts))
    return out


def describe(b: dict) -> str:
    name, inp = b.get("name", "?"), b.get("input") or {}
    if name == "Bash":
        return re.sub(r"\s+", " ", str(inp.get("command", "")))[:140]
    if name in ("Read", "Write", "Edit"):
        path = str(inp.get("file_path", ""))
        try:
            path = str(Path(path).resolve().relative_to(Path.cwd().resolve()))
        except Exception:
            pass
        extra = ""
        if name == "Read" and (inp.get("offset") or inp.get("limit")):
            extra = f" (lines {inp.get('offset', 1)}+{inp.get('limit', '')})"
        return path + extra
    if name in ("WebFetch", "WebSearch"):
        return str(inp.get("url") or inp.get("query") or "")[:140]
    if name in ("Grep", "Glob"):
        return str(inp.get("pattern", ""))[:100]
    if name == "Skill":
        return str(inp.get("skill", ""))
    return json.dumps(inp)[:100]


def phase_key(name: str, opts: dict) -> tuple[str, str]:
    if name == "start":
        return "setup", "Setup"
    if name == "paper" and opts.get("paper"):
        return f"paper:{opts['paper']}", f"Paper {opts['paper']}"
    if name == "feedback" and opts.get("item"):
        return f"feedback:{opts['item']}", f"Feedback {opts['item']}"
    return name, name.capitalize()


# ---------------------------------------------------------------- report

def _zero() -> dict:
    return {"calls": 0, "input": 0, "cache_write_5m": 0, "cache_write_1h": 0, "cache_read": 0,
            "output": 0, "thinking": 0, "cost": 0.0, "tool_calls": 0, "result_chars": 0, "seconds": 0.0}


def _ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def build_report(parsed: dict, meta: dict | None = None, from_last_start: bool = True) -> dict:
    meta = dict(meta or {})
    calls = parsed["calls"]
    start = 0
    mode = meta.get("mode")
    if from_last_start:
        for i, c in enumerate(calls):
            for name, opts in marks_in(c):
                if name == "start":
                    start, mode = i, opts.get("mode", mode)
    run = calls[start:]
    if not run:
        raise SystemExit("no API calls found in the log")
    notes = []
    if from_last_start and not any(n == "start" for c in calls for n, _ in marks_in(c)):
        notes.append("No `mark start` found: the report covers the whole log.")

    phases: dict[str, dict] = {}
    labels: dict[str, str] = {}
    order: list[str] = []
    tools: list[dict] = []
    per_call: list[dict] = []
    models = Counter()
    total = _zero()
    current, label = meta.get("initial_phase") or ("setup", "Setup")
    issue_date = None
    unpriced = set()
    for i, c in enumerate(run):
        for name, opts in marks_in(c):
            current, label = phase_key(name, opts)
        labels.setdefault(current, label)
        if current not in phases:
            phases[current] = _zero()
            order.append(current)
        t = token_parts(c["usage"])
        cost = cost_of(c["model"], t)
        if cost is None:
            unpriced.add(c["model"])
            cost = 0.0
        models[c["model"]] += 1
        ph = phases[current]
        nxt = _ts(run[i + 1]["ts"]) if i + 1 < len(run) else None
        here = _ts(c["ts"])
        secs = (nxt - here).total_seconds() if (nxt and here) else 0.0
        for agg in (ph, total):
            agg["calls"] += 1
            for k in ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output", "thinking"):
                agg[k] += t[k]
            agg["cost"] += cost
            agg["seconds"] += max(0.0, secs)
        what = []
        for b in c["blocks"]:
            if b.get("type") != "tool_use":
                continue
            r = parsed["results"].get(b.get("id"), {})
            desc = describe(b)
            # the whole command, not the 140-character description: a chained render can be long
            m = RENDER_RE.search(str((b.get("input") or {}).get("command", "")) if b.get("name") == "Bash" else desc)
            if m:
                issue_date = m.group(1)
            rec = {"phase": current, "tool": b.get("name"), "what": desc,
                   "result_chars": r.get("chars", 0), "error": r.get("error", False)}
            tools.append(rec)
            what.append(f"{b.get('name')}: {desc}")
            for agg in (ph, total):
                agg["tool_calls"] += 1
                agg["result_chars"] += rec["result_chars"]
        if not what:
            what = ["(writing a reply)" if any(b.get("type") == "text" for b in c["blocks"]) else "(thinking)"]
        per_call.append({"n": i + 1, "phase": current, "ts": c["ts"], "model": c["model"],
                         "cost": round(cost, 6), "output": t["output"], "thinking": t["thinking"],
                         "context": t["input"] + t["cache_write_5m"] + t["cache_write_1h"] + t["cache_read"],
                         "what": what[:4]})

    if unpriced:
        notes.append(f"No price for {', '.join(sorted(unpriced))}; their calls count as $0. Add them to scripts/pricing.json.")

    first, last = _ts(run[0]["ts"]), _ts(run[-1]["ts"])
    local_start = (first or dt.datetime.now(dt.timezone.utc)).astimezone()
    final = parsed.get("final") or {}
    reported = final.get("total_cost_usd")
    if reported is not None and meta.get("reported_offset"):  # resumed session: cumulative total
        reported = max(0.0, reported - meta["reported_offset"])
    if reported is not None:
        diff = reported - total["cost"]
        if abs(diff) > 0.01 + 0.03 * reported:
            notes.append(f"Claude Code's own total (${reported:.3f}) differs from the per-call sum by ${diff:+.3f}. "
                         "The difference is usage Claude Code doesn't log per call (for example the small model "
                         "WebFetch uses to read pages) and is not attributed to a phase.")
    else:
        notes.append("Terminal run: costs are summed from the session transcript. Calls Claude Code makes "
                     "outside the transcript (e.g. WebFetch's page-reading model) are not included, nor is "
                     "the final summary message written after this report.")

    issue_date = issue_date or meta.get("issue_date")
    titles = paper_titles(issue_date or local_start.date().isoformat())
    ph_list = []
    for k in order:
        p = phases[k]
        ph_list.append({"key": k, "label": labels[k], "group": k.split(":")[0],
                        "title": titles.get(k.split(":", 1)[1], "") if k.startswith("paper:") else "",
                        **{x: (round(v, 6) if isinstance(v, float) else v) for x, v in p.items()},
                        "share": round(p["cost"] / total["cost"], 4) if total["cost"] else 0})
    groups = defaultdict(_zero)
    for p in ph_list:
        g = groups[p["group"]]
        for k in _zero():
            g[k] += p[k]
    group_list = [{"group": g, **{k: (round(v, 6) if isinstance(v, float) else v) for k, v in groups[g].items()},
                   "share": round(groups[g]["cost"] / total["cost"], 4) if total["cost"] else 0}
                  for g in sorted(groups, key=lambda g: PHASE_ORDER.index(g) if g in PHASE_ORDER else 99)]

    tool_totals = defaultdict(lambda: {"calls": 0, "result_chars": 0, "errors": 0})
    for r in tools:
        tt = tool_totals[r["tool"]]
        tt["calls"] += 1
        tt["result_chars"] += r["result_chars"]
        tt["errors"] += r["error"]

    mode = mode or meta.get("mode") or "run"
    report = {
        "run_id": meta.get("run_id") or f"{local_start:%Y%m%d-%H%M%S}-{mode}",
        "mode": mode,
        "source": meta.get("source", "terminal"),
        "started": local_start.isoformat(timespec="seconds"),
        "ended": last.astimezone().isoformat(timespec="seconds") if last else None,
        "duration_s": round((last - first).total_seconds(), 1) if (first and last) else None,
        "date": local_start.date().isoformat(),
        "issue_date": issue_date,
        "models": dict(models),
        "model_requested": meta.get("model") or None,
        "effort": meta.get("effort") or parsed.get("effort"),
        "prompt": meta.get("prompt"),
        "status": meta.get("status"),
        "totals": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in total.items()},
        "reported_cost": reported,
        "reported_by_model": ({} if meta.get("reported_offset") else
                              {m: v.get("costUSD") for m, v in (final.get("modelUsage") or {}).items()}),
        "num_turns": final.get("num_turns"),
        "context_end": per_call[-1]["context"] if per_call else 0,
        "phases": ph_list,
        "groups": group_list,
        "tools": [{"tool": k, **v} for k, v in sorted(tool_totals.items(), key=lambda kv: -kv[1]["result_chars"])],
        "biggest_reads": sorted(tools, key=lambda r: -r["result_chars"])[:10],
        "priciest_calls": sorted(per_call, key=lambda c: -c["cost"])[:10],
        "calls": per_call,
        "notes": notes,
        "pricing": "API-equivalent list prices from scripts/pricing.json",
    }
    return report


def paper_titles(key: str) -> dict[str, str]:
    out = {}
    for c in read_json(CANDIDATES / f"{key[:10]}.json", {}).get("candidates", []):
        out[c["id"]] = c.get("title", "")
    for p in read_json(ISSUE_JSON / f"{key}.json", {}).get("papers", []):
        out[p["id"]] = p.get("title", out.get(p["id"], ""))
    return out


# ---------------------------------------------------------------- output

def k(n: float) -> str:
    n = float(n or 0)
    if n >= 1e6:
        return f"{n / 1e6:.2f}M"
    if n >= 1e3:
        return f"{n / 1e3:.1f}k"
    return f"{n:.0f}"


def usd(x) -> str:
    return "–" if x is None else (f"${x:.3f}" if x < 10 else f"${x:.2f}")


def dur(s) -> str:
    if not s:
        return "–"
    s = int(s)
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def report_md(r: dict) -> str:
    t = r["totals"]
    cw = t["cache_write_5m"] + t["cache_write_1h"]
    models = ", ".join(f"{m} ×{n}" for m, n in r["models"].items())
    L = [f"# Usage: {r['mode']} run, {r['started'][:16].replace('T', ' ')}", "",
         f"- **Source:** {r['source']}  ·  **Model:** {models}" + (f"  ·  **Effort:** {r['effort']}" if r.get("effort") else ""),
         f"- **API-equivalent cost:** {usd(t['cost'])}" + (f"  (Claude Code's own total: {usd(r['reported_cost'])})" if r.get("reported_cost") is not None else ""),
         f"- **API calls:** {t['calls']}  ·  **Tool calls:** {t['tool_calls']}  ·  **Duration:** {dur(r.get('duration_s'))}",
         f"- **Tokens:** {k(t['input'])} uncached input · {k(cw)} cache write · {k(t['cache_read'])} cache read · "
         f"{k(t['output'])} output (of which {k(t['thinking'])} thinking)",
         f"- **Context at the end:** {k(r['context_end'])} tokens", ""]
    if r.get("issue_date"):
        key = r["issue_date"]
        if key[:10] == r["date"]:
            md = "daily-paper.md" if len(key) == 10 else f"daily-paper-{key[11:]}.md"
            L += [f"Issue: [{key}]({md})", ""]
        else:
            L += [f"Issue: {key}", ""]
    L += ["## By phase", "", "| Phase | Calls | Cache write | Cache read | Output | Cost | Share | Time |",
          "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for p in r["phases"]:
        name = p["label"] + (f" — {p['title'][:60]}" if p.get("title") else "")
        L.append(f"| {name} | {p['calls']} | {k(p['cache_write_5m'] + p['cache_write_1h'])} | {k(p['cache_read'])} | "
                 f"{k(p['output'])} | {usd(p['cost'])} | {p['share'] * 100:.0f}% | {dur(p['seconds'])} |")
    papers = [p for p in r["phases"] if p["group"] == "paper"]
    if papers:
        avg = sum(p["cost"] for p in papers) / len(papers)
        L += ["", f"**Per paper (read + write):** {len(papers)} papers, average {usd(avg)} each, "
              f"{sum(p['share'] for p in papers) * 100:.0f}% of the run."]
    L += ["", "## What filled the context (largest tool results)", "",
          "Everything a tool returns is re-read (from cache) on every later call, so big results cost more than once.", "",
          "| Phase | Tool | What | ≈ tokens |", "|---|---|---|---:|"]
    for b in r["biggest_reads"]:
        L.append(f"| {b['phase']} | {b['tool']} | `{b['what'][:80]}` | {k(b['result_chars'] / 4)} |")
    L += ["", "## By tool", "", "| Tool | Calls | Result size ≈ tokens | Errors |", "|---|---:|---:|---:|"]
    for x in r["tools"]:
        L.append(f"| {x['tool']} | {x['calls']} | {k(x['result_chars'] / 4)} | {x['errors']} |")
    L += ["", "## Priciest API calls", "", "| # | Phase | Cost | Output | Context | Doing |", "|---:|---|---:|---:|---:|---|"]
    for c in r["priciest_calls"]:
        L.append(f"| {c['n']} | {c['phase']} | {usd(c['cost'])} | {k(c['output'])} | {k(c['context'])} | "
                 f"{'; '.join(c['what'])[:110].replace('|', '/')} |")
    if r["notes"]:
        L += ["", "## Notes", ""] + [f"- {n}" for n in r["notes"]]
    L += ["", f"*{r['pricing']}. On a Claude subscription these are not charges; they show relative usage.*", ""]
    return "\n".join(L)


def write_report(r: dict) -> Path:
    stem = f"usage-{r['started'][11:19].replace(':', '')}-{r['mode']}"
    d = ARCHIVE / r["date"]
    d.mkdir(parents=True, exist_ok=True)
    write_json(d / f"{stem}.json", r)
    (d / f"{stem}.md").write_text(report_md(r), encoding="utf-8")
    return d / f"{stem}.md"


def list_reports(limit: int = 200) -> list[dict]:
    out = []
    for p in sorted(ARCHIVE.glob("*/usage-*.json"), reverse=True)[:limit]:
        r = read_json(p, {})
        if not r:
            continue
        out.append({"file": f"{p.parent.name}/{p.name}", "run_id": r.get("run_id"), "mode": r.get("mode"),
                    "source": r.get("source"), "started": r.get("started"), "duration_s": r.get("duration_s"),
                    "models": r.get("models"), "effort": r.get("effort"), "status": r.get("status"),
                    "cost": r["totals"]["cost"], "reported_cost": r.get("reported_cost"),
                    "calls": r["totals"]["calls"], "output": r["totals"]["output"],
                    "issue_date": r.get("issue_date"),
                    "papers": sum(1 for p in r.get("phases", []) if p["group"] == "paper")})
    return sorted(out, key=lambda x: x["started"] or "", reverse=True)


def report_from_stream(path: Path, meta: dict) -> dict:
    """Web runs. Stream-json events carry each message's usage as of its first token
    (output counts are far too low), so read the run's own transcript for per-call
    usage and keep the stream only for Claude Code's final totals."""
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    parsed = parse_log(lines)
    sid = None
    for line in lines[:20]:
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") == "system" and d.get("session_id"):
            sid = d["session_id"]
            break
    tpath = find_transcript(sid) if sid else None
    if tpath:
        with open(tpath, encoding="utf-8") as f:
            tparsed = parse_log(f)
        # A resumed session's transcript also holds the earlier run's calls: keep only
        # the calls this run made (the ones in its own stream).
        mine = {c["id"] for c in parsed["calls"]}
        tparsed["calls"] = [c for c in tparsed["calls"] if c["id"] in mine]
        if tparsed["calls"]:
            tparsed["final"] = parsed["final"]
            parsed = tparsed
    r = build_report(parsed, meta, from_last_start=False)
    if not tpath:
        r["notes"].append("This run's transcript wasn't found, so per-call output tokens are undercounted; "
                          "trust Claude Code's own total.")
        write_report(r)
        return r
    write_report(r)
    return r


# ---------------------------------------------------------------- CLI

def main() -> None:
    utf8_stdout()
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mark")
    m.add_argument("phase")
    m.add_argument("--mode"); m.add_argument("--paper"); m.add_argument("--item")
    r = sub.add_parser("report")
    r.add_argument("--stream"); r.add_argument("--session")
    sub.add_parser("list")
    a = ap.parse_args()

    if a.cmd == "mark":
        extra = " ".join(f"{k}={v}" for k, v in (("mode", a.mode), ("paper", a.paper), ("item", a.item)) if v)
        print(f"[usage] phase: {a.phase} {extra}".rstrip())
    elif a.cmd == "report":
        if a.stream:
            rep = report_from_stream(Path(a.stream), {"source": "web"})
        else:
            if os.environ.get("DAILY_PAPER_RUN_ID"):
                print("[usage] web run: the server writes this run's usage report when the run ends.")
                return
            sid = a.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
            path = find_transcript(sid) if sid else None
            if not path:
                raise SystemExit("can't find this session's transcript (CLAUDE_CODE_SESSION_ID not set?)")
            with open(path, encoding="utf-8") as f:
                rep = build_report(parse_log(f), {"source": "terminal"})
            write_report(rep)
        t = rep["totals"]
        print(f"[usage] {rep['mode']} run: {usd(t['cost'])} API-equivalent, {t['calls']} API calls, "
              f"{k(t['output'])} output tokens, {dur(rep['duration_s'])}")
        for g in rep["groups"]:
            print(f"   {g['group']:<10} {usd(g['cost']):>8}  {g['share'] * 100:4.0f}%")
        print(f"   report: archive/{rep['date']}/usage-{rep['started'][11:19].replace(':', '')}-{rep['mode']}.md")
    elif a.cmd == "list":
        for x in list_reports(30):
            print(f"{x['started'][:16]}  {x['mode']:<8} {x['source']:<8} {usd(x['cost']):>8}  {x['calls']:>4} calls  {x['file']}")


if __name__ == "__main__":
    main()
