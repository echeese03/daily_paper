"""Runs started from the web page: launch `claude -p "/daily-paper ..."` headless,
stream its progress, and write a usage report when it ends.

One run at a time. Each run keeps data/runs/<id>/meta.json, stream.jsonl (Claude
Code's stream-json output, the source for the usage report), events.jsonl (the
progress lines shown on the page) and stderr.txt.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import usage
from common import ROOT, RUNS, read_json, write_json

# Tools pre-approved for web runs (the skill's own allowed-tools). Nothing else is.
ALLOWED_TOOLS = ["Bash(python scripts/*)", "Bash(python3 scripts/*)", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch", "WebSearch"]
MODELS = {"": "Claude Code default", "claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5",
          "claude-haiku-5-5": "Haiku 5.5", "claude-fable-5-2": "Fable 5.2"}
EFFORTS = ["", "low", "medium", "high", "xhigh", "max"]
# Session variables from a Claude Code session that may have started this server;
# a fresh headless run must not inherit them.
STRIP_ENV = ["CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT",
             "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ATTENDED",
             "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_PID", "CLAUDE_EFFORT", "AI_AGENT"]
MAX_EVENTS = 400
SLOW_SECONDS = 90
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-(full|respond|import)$")
GUIDE_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")  # share.py saved-guide ids


def fmt_secs(s: float) -> str:
    s = int(s)
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def claude_exe() -> str | None:
    for c in (shutil.which("claude"), os.environ.get("CLAUDE_CODE_EXECPATH"),
              str(Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude"))):
        if c and Path(c).exists():
            return c
    return None


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class RunManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.current: dict | None = None  # {"meta", "proc", "events", "stopping"}
        RUNS.mkdir(parents=True, exist_ok=True)
        for p in RUNS.glob("*/meta.json"):  # runs cut off by a server restart
            m = read_json(p, {})
            if m.get("status") == "running":
                m["status"], m["ended"] = "interrupted", m.get("ended") or now()
                write_json(p, m)

    # ------------------------------------------------------------ start / stop

    def start(self, opts: dict) -> dict:
        """New run, or with {"reply_to": run_id, "message": ...} a reply that resumes that
        run's Claude session so Claude can fix what went wrong and carry on."""
        parent = None
        if opts.get("reply_to"):
            rid = str(opts["reply_to"])
            parent = read_json(RUNS / rid / "meta.json", None) if RUN_ID_RE.match(rid) else None
            if not parent:
                raise ValueError("no such run to reply to")
            if not parent.get("session_id"):
                raise ValueError("that run never started a Claude session, so there is nothing to resume; start over instead")
            message = str(opts.get("message") or "").strip()
            if not message:
                raise ValueError("write a message for Claude")
            if len(message) > 4000:
                raise ValueError("message too long (4000 characters max)")
            mode = parent["mode"]
            model = opts["model"] if opts.get("model") is not None else parent.get("model") or ""
            effort = opts["effort"] if opts.get("effort") is not None else parent.get("effort") or ""
            prompt = message
        else:
            mode = opts.get("mode")
            if mode not in ("full", "respond", "import"):
                raise ValueError("mode must be full, respond or import")
            model = opts.get("model") or ""
            effort = opts.get("effort") or ""
            prompt = "/daily-paper respond"
            if mode == "import":  # build a new issue from a friend's saved guide (share.py)
                if not GUIDE_ID_RE.match(str(opts.get("guide") or "")):
                    raise ValueError("import needs a saved guide id")
                prompt = f"/daily-paper import {opts['guide']}"
            if mode == "full":
                prompt = "/daily-paper"
                if opts.get("papers"):
                    n = int(opts["papers"])
                    if not 1 <= n <= 15:
                        raise ValueError("papers must be 1-15")
                    prompt += f" --papers {n}"
                if opts.get("depth"):
                    if opts["depth"] not in ("skim", "medium", "deep"):
                        raise ValueError("bad depth")
                    prompt += f" --depth {opts['depth']}"
        if model not in MODELS:
            raise ValueError("unknown model")
        if effort not in EFFORTS:
            raise ValueError("unknown effort")
        exe = claude_exe()
        if not exe:
            raise RuntimeError("can't find the claude command")
        with self.lock:
            if self.current and self.current["proc"].poll() is None:
                raise RuntimeError("a run is already in progress")
            started = dt.datetime.now().astimezone()
            run_id = f"{started:%Y%m%d-%H%M%S}-{mode}"
            d = RUNS / run_id
            d.mkdir(parents=True, exist_ok=True)
            args = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose"]
            if parent:
                args += ["--resume", parent["session_id"]]
            if model:
                args += ["--model", model]
            if effort:
                args += ["--effort", effort]
            args += ["--allowedTools", *ALLOWED_TOOLS]
            env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
            env["DAILY_PAPER_RUN_ID"] = run_id
            # Slow steps (a fetch over a slow network) shouldn't hit Claude Code's 2-minute
            # Bash default and get pushed to the background mid-run.
            env.setdefault("BASH_DEFAULT_TIMEOUT_MS", "600000")
            env.setdefault("BASH_MAX_TIMEOUT_MS", "1800000")
            # Own process group / session, so Stop ends Claude and every tool it started.
            # On Windows also no console window (a scheduled run starts from pythonw).
            extra = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                     if os.name == "nt" else {"start_new_session": True})
            stderr = open(d / "stderr.txt", "w", encoding="utf-8")
            proc = subprocess.Popen(args, cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=stderr, **extra)
            meta = {"id": run_id, "mode": mode, "prompt": prompt, "model": model, "effort": effort,
                    "reply_to": parent["id"] if parent else None,
                    "status": "running", "started": started.isoformat(timespec="seconds"), "ended": None,
                    "pid": proc.pid, "phase": "replying" if parent else "starting", "summary": None,
                    "usage_file": None, "cost": None, "reported_cost": None, "issue_date": None,
                    "denied": [], "session_id": None, "problem": None, "exit_code": None,
                    "result_subtype": None, "stderr_tail": "", "slow_steps": [], "tool_errors": []}
            write_json(d / "meta.json", meta)
            self.current = {"meta": meta, "proc": proc, "events": [], "stopping": False, "dir": d,
                            "stderr": stderr, "pending": {}}
            threading.Thread(target=self._pump, args=(self.current,), daemon=True).start()
            return meta

    def stop(self, run_id: str) -> bool:
        cur = self.current
        if not cur or cur["meta"]["id"] != run_id or cur["proc"].poll() is not None:
            return False
        cur["stopping"] = True
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(cur["proc"].pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            try:
                os.killpg(cur["proc"].pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        return True

    # ------------------------------------------------------------ reading the stream

    def _event(self, cur: dict, kind: str, text: str) -> None:
        ev = {"ts": now(), "kind": kind, "text": text[:400]}
        cur["events"].append(ev)
        del cur["events"][:-MAX_EVENTS]
        with open(cur["dir"] / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    def _tool_result(self, cur: dict, block: dict) -> None:
        meta = cur["meta"]
        pend = cur["pending"].pop(block.get("tool_use_id"), None)
        content = block.get("content")
        if isinstance(content, list):
            text = "\n".join(x.get("text", "") for x in content if isinstance(x, dict))
        else:
            text = str(content or "")
        text = text.strip()
        desc = pend[0] if pend else "tool"
        secs = time.monotonic() - pend[1] if pend else 0
        last = text.splitlines()[-1][:200] if text else ""
        if block.get("is_error"):
            msg = f"{desc} failed: {text[:300]}"
            meta["tool_errors"] = (meta["tool_errors"] + [msg])[-10:]
            self._event(cur, "error", msg)
        if re.search(r"running in (the )?background|timed out|time limit", text[:600], re.I):
            self._event(cur, "warn", f"{desc}: {text[:300]}")
        if secs >= SLOW_SECONDS:
            msg = f"{desc} took {fmt_secs(secs)}" + (f" (last output: {last})" if last else "")
            meta["slow_steps"] = (meta["slow_steps"] + [msg])[-10:]
            self._event(cur, "slow", msg)

    def _pump(self, cur: dict) -> None:
        meta, proc, d = cur["meta"], cur["proc"], cur["dir"]
        self._event(cur, "info", ("Reply to Claude: " if meta.get("reply_to") else "Started: ") + meta["prompt"][:300])
        final = None
        with open(d / "stream.jsonl", "w", encoding="utf-8") as raw:
            for bline in proc.stdout:
                line = bline.decode("utf-8", "replace")
                raw.write(line)
                raw.flush()
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = ev.get("type")
                if t == "system" and ev.get("subtype") == "init":
                    meta["session_id"] = ev.get("session_id")
                    write_json(d / "meta.json", meta)  # so even an interrupted run can be resumed
                    self._event(cur, "info", f"Claude Code session {ev.get('session_id', '')[:8]} on {ev.get('model')}")
                elif t == "assistant":
                    for b in (ev.get("message") or {}).get("content") or []:
                        if b.get("type") == "tool_use":
                            cur["pending"][b.get("id")] = (f"{b.get('name')}: {usage.describe(b)[:120]}", time.monotonic())
                            fake = {"blocks": [b]}
                            marks = usage.marks_in(fake)
                            if marks:
                                name, o = marks[-1]
                                label = usage.phase_key(name, o)[1]
                                meta["phase"] = label
                                self._event(cur, "phase", label)
                                rest = usage.MARK_RE.sub("", str((b.get("input") or {}).get("command", "")))
                                if not re.search(r"scripts/(?!usage\.py)\w+\.py|usage\.py\s+(report|list)", rest):
                                    continue
                            self._event(cur, "tool", f"{b.get('name')}: {usage.describe(b)}")
                        elif b.get("type") == "text" and b.get("text", "").strip():
                            self._event(cur, "text", b["text"].strip())
                elif t == "user":
                    content = (ev.get("message") or {}).get("content")
                    for b in content if isinstance(content, list) else []:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            self._tool_result(cur, b)
                elif t == "result":
                    final = ev
        proc.wait()
        cur["stderr"].close()
        meta["ended"] = now()
        meta["exit_code"] = proc.returncode
        err = (d / "stderr.txt").read_text(encoding="utf-8", errors="replace").strip()
        meta["stderr_tail"] = err[-1500:]
        offset = 0.0
        if meta.get("reply_to"):  # a resumed session reports its cumulative cost
            pm = read_json(RUNS / meta["reply_to"] / "meta.json", {})
            offset = pm.get("session_cost") or pm.get("reported_cost") or 0.0
        if final:
            meta["summary"] = final.get("result")
            meta["session_cost"] = final.get("total_cost_usd")
            if final.get("total_cost_usd") is not None:
                meta["reported_cost"] = max(0.0, final["total_cost_usd"] - offset)
            meta["result_subtype"] = final.get("subtype")
            meta["denied"] = [f"{x.get('tool_name')}: {json.dumps(x.get('tool_input'))[:150]}"
                              for x in final.get("permission_denials") or []]
            for x in meta["denied"]:
                self._event(cur, "error", f"Permission denied (not pre-approved): {x}")
        try:
            rep = usage.report_from_stream(d / "stream.jsonl", {
                "run_id": meta["id"], "mode": meta["mode"], "source": "web", "model": meta["model"],
                "effort": meta["effort"], "prompt": meta["prompt"], "status": "?",
                "initial_phase": ("reply", "Reply") if meta.get("reply_to") else None,
                "reported_offset": offset})
            meta["cost"] = rep["totals"]["cost"]
            meta["issue_date"] = rep.get("issue_date")
            meta["usage_file"] = f"{rep['date']}/usage-{rep['started'][11:19].replace(':', '')}-{rep['mode']}.json"
        except SystemExit as e:
            rep = None
            self._event(cur, "info", f"No usage report: {e}")
        except Exception as e:  # never lose the run record over a report bug
            rep = None
            self._event(cur, "error", f"Usage report failed: {e}")
        meta["status"], meta["problem"] = self._verdict(cur, final, err)
        if rep:  # record the final status in the report too
            rep["status"] = meta["status"]
            usage.write_report(rep)
            self._event(cur, "info", f"Usage report written: archive/{meta['usage_file'][:-5]}.md")
        if meta["problem"]:
            self._event(cur, "error", meta["problem"])
        self._event(cur, "done", f"Run {meta['status']}")
        write_json(d / "meta.json", meta)

    def _verdict(self, cur: dict, final: dict | None, err: str) -> tuple[str, str | None]:
        meta, proc = cur["meta"], cur["proc"]
        if cur["stopping"]:
            return "stopped", "You stopped this run."
        if proc.returncode != 0 or not final or final.get("is_error"):
            why = {"error_max_turns": "it hit Claude Code's turn limit",
                   "error_during_execution": "an error stopped it partway",
                   "error_max_budget_usd": "it hit its spending limit"}.get(meta.get("result_subtype") or "")
            parts = [f"Claude Code stopped with exit code {proc.returncode}" + (f": {why}." if why else ".")]
            if not final:
                parts.append("It never sent a final result, so it most likely crashed or was killed.")
            if err:
                parts.append("Its last error output: " + err.strip().splitlines()[-1][:300])
            return "failed", " ".join(parts)
        if meta["mode"] in ("full", "import") and not meta.get("issue_date"):
            return "incomplete", ("Claude finished without publishing an issue (render.py never ran). "
                                  "Its last message is below; reply to tell it how to carry on.")
        return "done", None

    # ------------------------------------------------------------ queries

    def get(self, run_id: str, since: int = 0) -> dict | None:
        cur = self.current
        if cur and cur["meta"]["id"] == run_id:
            evs = cur["events"]
            return {**cur["meta"], "events": evs[since:], "event_count": len(evs)}
        d = RUNS / run_id
        if not (d / "meta.json").exists() or not d.parent == RUNS:
            return None
        evs = []
        if (d / "events.jsonl").exists():
            evs = [json.loads(l) for l in (d / "events.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        return {**read_json(d / "meta.json", {}), "events": evs[since:], "event_count": len(evs)}

    def list(self, limit: int = 20) -> list[dict]:
        metas = [read_json(p, {}) for p in sorted(RUNS.glob("*/meta.json"), reverse=True)[:limit]]
        cur = self.current
        if cur:
            metas = [cur["meta"] if m.get("id") == cur["meta"]["id"] else m for m in metas]
        return metas

    def active(self) -> dict | None:
        cur = self.current
        if cur and cur["proc"].poll() is None:
            return cur["meta"]
        return None
