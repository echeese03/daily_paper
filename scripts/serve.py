"""Serve the Daily Paper site and its API (feedback, runs, profile, usage).

  python scripts/serve.py                 http://localhost:8787
  python scripts/serve.py --port 8790     another port (or set server_port in profile.md)

It listens on this computer only (127.0.0.1). There is no login, and the page can
start runs that use your Claude account, so it isn't meant to be reachable from other
machines. Writes are accepted only from the same origin.

API
  GET  /api/status                        open comment count + the active run
  GET  /api/feedback?issue=D              feedback for one issue, with replies
  GET  /api/feedback/open                 every item still waiting for a reply
GET  /api/ratings                       each paper's latest rating {paper_id: 1-5} (Graph page stars)
  POST /api/feedback                      {"issue", "paper_id"|null, "rating"?, "text"?}
  GET  /api/profile                       raw text, parsed fields, warnings, version
  PUT  /api/profile                       {"raw", "version"}          (raw editor)
  PUT  /api/profile/form                  {"struct", "version"}       (form editor)
  GET  /api/options                       models, efforts, profile defaults
  GET  /api/runs                          recent web runs
  POST /api/runs                          {"mode": "full"|"respond", "papers"?, "depth"?, "model"?, "effort"?}
                                          or {"reply_to": <run id>, "message": "..."} to resume that run
  GET  /api/runs/<id>/stream.jsonl        raw logs (also stderr.txt, events.jsonl)
  GET  /api/runs/<id>?since=N             run status + progress events
  POST /api/runs/<id>/stop
  GET  /api/usage                         all usage reports (terminal and web)
  GET  /api/usage/<date>/<file>.json      one report
  GET  /api/issues/<key>/guide.md         a guide to rebuild the issue for a friend (?download=1 for a file)
  POST /api/import                        {"text": <a friend's guide>, "shared_by"?, "model"?, "effort"?}
                                          saves it and starts a run that builds it as a new issue;
                                          {"issue"} instead if it was built before
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import feedback
import profile_store as prof
import render
import runs as runsmod
import share
import usage
from common import ARCHIVE, ISSUE_RE, PROFILE, load_profile, utf8_stdout, SITE

MAX_BODY = 256 * 1024
MAX_IMPORT = 1024 * 1024
GUIDE_RE = re.compile(r"^/api/issues/([^/]+)/guide\.md$")
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-(full|respond|import)$")
USAGE_RE = re.compile(r"^/api/usage/(\d{4}-\d{2}-\d{2})/(usage-\d{6}-[\w-]+\.json)$")
RUNS: runsmod.RunManager | None = None


def public(item: dict) -> dict:
    r = item.get("response")
    return {"id": item["id"], "ts": item["ts"], "issue": item["issue"], "paper_id": item["paper_id"],
            "kind": item["kind"], "rating": item.get("rating"), "text": item.get("text"),
            "status": item["status"],
            "response": ({"text": r.get("text", ""), "changes": r.get("changes", []), "ts": r["ts"]}
                         if r else None)}


class Handler(SimpleHTTPRequestHandler):
    server_version = "DailyPaper/0.2"

    def log_message(self, fmt, *args):
        if "/api/" in (self.path or "") and self.command != "GET":
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(self, code: int, body: str, ctype: str, filename: str = "") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit: int = MAX_BODY):
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
            self._json(403, {"error": "cross-origin request refused"})
            return None
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._json(415, {"error": "send application/json"})
            return None
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > limit:
            self._json(413, {"error": "body too large or empty"})
            return None
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid JSON"})
            return None

    # ------------------------------------------------------------ GET

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        if not path.startswith("/api/"):
            return super().do_GET()
        if path == "/api/status":
            items = feedback.load_all()
            return self._json(200, {"open": sum(1 for i in items if i["status"] == "open" and i["kind"] == "comment"),
                                    "open_ratings": sum(1 for i in items if i["status"] == "open" and i["kind"] == "rating"),
                                    "running": RUNS.active()})
        if path == "/api/feedback":
            issue = q.get("issue", [""])[0]
            if not ISSUE_RE.match(issue):
                return self._json(400, {"error": "issue=<YYYY-MM-DD[-N]> required"})
            return self._json(200, {"items": [public(i) for i in feedback.for_issue(issue)]})
        if path == "/api/ratings":
            return self._json(200, {"ratings": feedback.paper_ratings()})
        if path == "/api/feedback/open":
            out, cache = [], {}
            for it in feedback.load_all():
                if it["status"] != "open":
                    continue
                papers = cache.setdefault(it["issue"], feedback.issue_papers(it["issue"]))
                out.append({**public(it), "paper_title": papers.get(it["paper_id"] or "", {}).get("title")})
            return self._json(200, {"items": sorted(out, key=lambda x: x["ts"], reverse=True)})
        if path == "/api/profile":
            return self._json(200, prof.get())
        if path == "/api/options":
            cfg = load_profile()["config"]
            return self._json(200, {"models": runsmod.MODELS, "efforts": runsmod.EFFORTS,
                                    "defaults": {"papers": cfg["papers_per_issue"], "depth": cfg["depth"]},
                                    "claude_found": bool(runsmod.claude_exe())})
        if path == "/api/runs":
            return self._json(200, {"runs": RUNS.list(), "active": RUNS.active()})
        m = re.match(r"^/api/runs/([^/]+)/(stream\.jsonl|stderr\.txt|events\.jsonl)$", path)
        if m:  # raw logs of a run, for digging into a failure
            f = runsmod.RUNS / m.group(1) / m.group(2)
            if not RUN_ID_RE.match(m.group(1)) or not f.exists():
                return self._json(404, {"error": "no such log"})
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        m = re.match(r"^/api/runs/([^/]+)$", path)
        if m:
            if not RUN_ID_RE.match(m.group(1)):
                return self._json(404, {"error": "no such run"})
            since = int(q.get("since", ["0"])[0] or 0)
            r = RUNS.get(m.group(1), since)
            return self._json(200, r) if r else self._json(404, {"error": "no such run"})
        if path == "/api/usage":
            return self._json(200, {"reports": usage.list_reports()})
        m = GUIDE_RE.match(path)
        if m:
            key = m.group(1)
            if not ISSUE_RE.match(key) or not (render.ISSUE_JSON / f"{key}.json").exists():
                return self._json(404, {"error": "no such issue"})
            try:
                body = share.guide(key)
            except render.RenderError as e:
                return self._json(409, {"error": str(e)})
            name = f"daily-paper-guide-{key}.md" if q.get("download") else ""
            return self._text(200, body, "text/markdown", name)
        m = USAGE_RE.match(path)
        if m:
            f = ARCHIVE / m.group(1) / m.group(2)
            if f.exists():
                return self._json(200, json.loads(f.read_text(encoding="utf-8")))
        return self._json(404, {"error": "not found"})

    # ------------------------------------------------------------ POST / PUT

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/import":
            data = self._body(MAX_IMPORT)
            if data is None:
                return
            try:
                saved = share.save(str(data.get("text") or ""), str(data.get("shared_by") or ""))
            except share.ShareError as e:
                return self._json(400, {"error": str(e)})
            if saved["issue"]:  # built before: just open it
                return self._json(200, {**saved, "url": f"{saved['issue']}.html"})
            try:
                run = RUNS.start({"mode": "import", "guide": saved["id"],
                                  "model": data.get("model") or "", "effort": data.get("effort") or ""})
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except RuntimeError as e:  # a run is already going; the guide stays saved
                return self._json(409, {"error": f"{e}. Try again when it finishes.", **saved})
            return self._json(201, {**saved, "run": run, "url": "desk.html"})
        if path == "/api/feedback":
            data = self._body()
            if data is None:
                return
            try:
                rating = data.get("rating")
                item = feedback.add_item(str(data.get("issue", "")), data.get("paper_id") or None,
                                         int(rating) if rating not in (None, "") else None,
                                         data.get("text"), source="web")
            except (ValueError, TypeError) as e:
                return self._json(400, {"error": str(e)})
            item["response"], item["status"] = None, "open"
            return self._json(201, public(item))
        if path == "/api/runs":
            data = self._body()
            if data is None:
                return
            try:
                return self._json(201, RUNS.start(data))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except RuntimeError as e:
                return self._json(409, {"error": str(e)})
        m = re.match(r"^/api/runs/([^/]+)/stop$", path)
        if m:
            if self._body() is None:
                return
            ok = RUN_ID_RE.match(m.group(1)) and RUNS.stop(m.group(1))
            return self._json(200 if ok else 409, {"stopped": bool(ok)})
        return self._json(404, {"error": "not found"})

    def do_PUT(self):
        path = urllib.parse.urlsplit(self.path).path
        if path not in ("/api/profile", "/api/profile/form"):
            return self._json(404, {"error": "not found"})
        data = self._body()
        if data is None:
            return
        if data.get("version") != prof.version():
            return self._json(409, {"error": "profile.md changed since you opened it (a run may have updated "
                                             "Learned preferences). Reload to see the latest version.",
                                    "current": prof.get()})
        try:
            if path == "/api/profile":
                raw = str(data.get("raw", ""))
            else:
                s = data.get("struct") or {}
                cfg = s.get("config") or {}
                errs = prof.validate_config(cfg)
                if errs:
                    return self._json(400, {"error": "; ".join(errs)})
                raw = prof.render_struct(s, PROFILE.read_text(encoding="utf-8"))
        except (TypeError, KeyError, AttributeError) as e:
            return self._json(400, {"error": f"malformed profile data: {e}"})
        errs, warns = prof.check_raw(raw)
        if errs:
            return self._json(400, {"error": "; ".join(errs), "warnings": warns})
        prof.save(raw)
        return self._json(200, {**prof.get(), "saved": True})


def main() -> None:
    global RUNS
    utf8_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int)
    a = ap.parse_args()
    port = a.port or load_profile()["config"]["server_port"]
    try:  # rebuild pages so they match the current code
        render.render_all()
    except Exception as e:  # never keep the server from starting
        print(f"startup re-render failed: {e}", file=sys.stderr, flush=True)
        render.install_static()
    RUNS = runsmod.RunManager()
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(SITE)))
    except OSError as e:
        raise SystemExit(f"Can't listen on port {port} ({e}). If the page is already running, open "
                         f"http://localhost:{port}/ ; otherwise pick another port with --port.")
    print(f"Daily Paper: http://localhost:{port}/   (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
