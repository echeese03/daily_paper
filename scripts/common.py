"""Shared helpers: paths, profile parsing, HTTP, JSON/JSONL storage."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CANDIDATES = DATA / "candidates"
ISSUE_JSON = DATA / "issues"
PAPERS = DATA / "papers"
ARCHIVE = ROOT / "archive"          # archive/<date>/daily-paper.md + usage-*.md/json
SITE = ROOT / "site"
RUNS = DATA / "runs"                # web-started runs: meta + raw stream
PRICING = ROOT / "scripts" / "pricing.json"
TEMPLATES = ROOT / "templates"
PROFILE = ROOT / "profile.md"
SEEN = DATA / "seen.json"
STATE = DATA / "state.json"
FEEDBACK = DATA / "feedback.jsonl"
RESPONSES = DATA / "responses.jsonl"

USER_AGENT = "daily-paper/0.1 (personal research digest)"
ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}$")
# Papers not on arXiv (journal/conference papers found through OpenAlex) use their OpenAlex id.
OPENALEX_ID_RE = re.compile(r"^W\d{5,12}$")
PAPER_ID_RE = re.compile(rf"{ARXIV_ID_RE.pattern}|{OPENALEX_ID_RE.pattern}")
INSTITUTIONS = DATA / "institutions.json"   # OpenAlex institution cache (names, homepages)
VENUE_SOURCES = DATA / "venue_sources.json" # profile venue name -> OpenAlex source id
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# An issue key is its date, plus "-N" for the Nth issue of that day (2026-12-16-2).
ISSUE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-([2-9]|[1-9]\d+))?$")
WEIGHTS = {"high": 3, "medium": 2, "low": 1}


def utf8_stdout() -> None:
    # Windows consoles default to cp1252; paper text is full of unicode.
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass


def today() -> str:
    return dt.date.today().isoformat()


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def split_issue(key: str) -> tuple[str, int]:
    """'2026-12-16-2' -> ('2026-12-16', 2); '2026-12-16' -> ('2026-12-16', 1)."""
    m = ISSUE_RE.match(key or "")
    if not m:
        raise ValueError(f"bad issue key {key!r} (YYYY-MM-DD or YYYY-MM-DD-N)")
    return m.group(1), int(m.group(2) or 1)


def issue_key(date: str, edition: int = 1) -> str:
    return date if edition <= 1 else f"{date}-{edition}"


def ordinal(n: int) -> str:
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def issue_md_path(key: str) -> Path:
    date, n = split_issue(key)
    return ARCHIVE / date / ("daily-paper.md" if n == 1 else f"daily-paper-{n}.md")


def is_published(key: str) -> bool:
    """Rendered for real (not a half-built issue from a run that died)."""
    data = read_json(ISSUE_JSON / f"{key}.json", None)
    if not data or not data.get("papers"):
        return False
    return bool(data.get("published")) or (SITE / f"{key}.html").exists()


def published_issues() -> list[str]:
    """Published issue keys, oldest first (by date, then edition)."""
    keys = [p.stem for p in ISSUE_JSON.glob("*.json") if ISSUE_RE.match(p.stem)]
    return sorted((k for k in keys if is_published(k)), key=split_issue)


def strip_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id.strip())


# ---------------------------------------------------------------- HTTP

_V4_ONLY: set[str] = set()      # hosts whose IPv6 route doesn't work from this machine
_PROBED: set[str] = set()
_real_getaddrinfo = socket.getaddrinfo


def _getaddrinfo(host, *args, **kwargs):
    res = _real_getaddrinfo(host, *args, **kwargs)
    if host in _V4_ONLY:
        v4 = [r for r in res if r[0] == socket.AF_INET]
        return v4 or res
    return res


socket.getaddrinfo = _getaddrinfo


def _probe_ipv6(host: str) -> None:
    """A broken IPv6 route makes every request hang for its full timeout before
    falling back to IPv4 (common on home servers). Check once per host, quickly."""
    if host in _PROBED or not host:
        return
    _PROBED.add(host)
    if os.environ.get("DAILY_PAPER_IPV4") == "1":
        _V4_ONLY.add(host)
        return
    try:
        v6 = _real_getaddrinfo(host, 443, socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return
    for *_, addr in v6[:1]:
        try:
            with socket.create_connection(addr[:2], timeout=4):
                return
        except OSError:
            _V4_ONLY.add(host)
            log(f"[net] IPv6 to {host} doesn't connect; using IPv4 for it")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def http_get(url: str, *, timeout: int = 60, retries: int = 3, data: bytes | None = None,
             headers: dict | None = None, rate_limit_wait: int = 10) -> tuple[str, bytes]:
    """GET (or POST when data is given). Returns (final_url, body). Retries on 429/5xx
    and network errors, logging each retry and any slow request to stderr. On 429/503
    waits Retry-After if given, else rate_limit_wait * 2**attempt (capped at 300s)."""
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    host = urllib.parse.urlsplit(url).hostname or ""
    _probe_ipv6(host)
    last: Exception | None = None
    for attempt in range(retries):
        t0 = time.monotonic()
        wait = 3 * (attempt + 1)
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                took = time.monotonic() - t0
                if took > 20:
                    log(f"[net] {host} took {took:.0f}s")
                return r.geturl(), body
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (408, 429) and e.code < 500:
                raise
            if e.code in (429, 503):
                # Rate limited / overloaded: honor Retry-After, else back off hard
                # (arXiv in particular keeps throttling clients that retry quickly).
                wait = min(rate_limit_wait * 2 ** attempt, 300)
                ra = (e.headers or {}).get("Retry-After", "")
                if ra.strip().isdigit():
                    wait = min(max(int(ra), 1), 600)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
        if attempt + 1 < retries:
            log(f"[net] {host}: {last} after {time.monotonic() - t0:.0f}s; retry {attempt + 2}/{retries} in {wait}s")
            time.sleep(wait)
    assert last is not None
    log(f"[net] {host}: giving up after {retries} attempts ({last})")
    raise last


def openalex(path: str, params: dict | None = None, *, timeout: int = 60, retries: int = 3) -> dict:
    """GET api.openalex.org/<path> as JSON. Without a key OpenAlex allows about 1000
    list calls a day; set OPENALEX_API_KEY (free at openalex.org) for more."""
    params = dict(params or {})
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    url = f"https://api.openalex.org/{path.lstrip('/')}"
    if params:
        url += "?" + urllib.parse.urlencode(params, safe=":|,")
    _, body = http_get(url, timeout=timeout, retries=retries)
    return json.loads(body)


def short_oa_id(url_or_id: str) -> str:
    """'https://openalex.org/I123' -> 'I123'."""
    return (url_or_id or "").rstrip("/").rsplit("/", 1)[-1]


def clean_institution(name: str, kind: str = "company") -> str:
    """OpenAlex disambiguates companies by country: 'Meta (United States)' -> 'Meta'.
    Universities keep theirs ('HKUST (Guangzhou)' is a different campus)."""
    name = (name or "").strip()
    return re.sub(r"\s*\([^()]*\)$", "", name).strip() if kind == "company" else name


# ---------------------------------------------------------------- JSON storage

def read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def append_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- profile.md

def _parse_scalar(v: str):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    return v.strip("'\"")


def _csv(v: str) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()]


TEMPLATE_MARK = "<!-- TEMPLATE:"
UNFILLED_PROFILE = ("profile.md is still the unfilled template. Run /daily-paper-setup in Claude Code to "
                    "fill it in (or replace the placeholders yourself and delete the TEMPLATE comment).")
NO_PROFILE = ("There's no profile.md yet. Open Claude Code in this folder and run /daily-paper-setup "
              "to create one (or copy profile.example.md to profile.md and edit it).")


def load_profile(path: Path = PROFILE) -> dict:
    """Parse profile.md into {config, topics, exclude, authors, labs, venues, raw}.

    Format (see profile.md): YAML-ish frontmatter of `key: value` lines, then
    `### Topic name (weight: high)` headings followed by a `keywords:` line.
    """
    if not path.exists():
        raise SystemExit(NO_PROFILE)
    text = path.read_text(encoding="utf-8")
    config: dict = {}
    body = text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if m:
        body = text[m.end():]
        for line in m.group(1).splitlines():
            line = line.split(" #", 1)[0].rstrip()
            if ":" in line and not line.lstrip().startswith("#"):
                k, v = line.split(":", 1)
                config[k.strip()] = _parse_scalar(v)

    topics, exclude, authors, labs, venues = [], [], [], [], []
    section = None
    current = None
    for line in body.splitlines():
        h2 = re.match(r"^##\s+(.*)", line)
        h3 = re.match(r"^###\s+(.*?)\s*(?:\(weight:\s*(\w+)\))?\s*$", line)
        if h2 and not line.startswith("###"):
            section = h2.group(1).strip().lower()
            current = None
            continue
        if h3 and section and section.startswith("interests"):
            current = {"name": h3.group(1).strip(),
                       "weight": (h3.group(2) or "medium").lower(), "keywords": []}
            topics.append(current)
            continue
        kv = re.match(r"^\s*(keywords|authors|labs|venues)\s*:\s*(.*)$", line, re.I)
        if not kv:
            continue
        key, val = kv.group(1).lower(), kv.group(2)
        if section and section.startswith("interests") and current and key == "keywords":
            current["keywords"] += _csv(val)
        elif section and section.startswith("exclude") and key == "keywords":
            exclude += _csv(val)
        elif section and section.startswith("watchlist"):
            {"authors": authors, "labs": labs, "venues": venues}.get(key, []).extend(_csv(val))

    config.setdefault("papers_per_issue", 6)
    config.setdefault("depth", "medium")
    config.setdefault("lookback_days", 3)
    config.setdefault("max_candidates_for_review", 60)
    config.setdefault("hf_min_upvotes", 10)
    config.setdefault("arxiv_categories", ["cs.LG", "cs.CL", "cs.AI", "cs.RO"])
    config.setdefault("server_port", 8787)
    return {"config": config, "topics": topics, "exclude": exclude,
            "authors": authors, "labs": labs, "venues": venues, "raw": text}


def keyword_pattern(kw: str) -> re.Pattern:
    """Case-insensitive match; word boundaries so 'RL' doesn't match 'world'."""
    esc = re.escape(kw.strip()).replace(r"\ ", r"[\s\-]+")
    return re.compile(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])", re.I)
