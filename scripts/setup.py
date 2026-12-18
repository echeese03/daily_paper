"""Helpers for /daily-paper-setup.

  python scripts/setup.py check            this computer: OS, Python, Claude Code, profile
  python scripts/setup.py install FILE     validate a drafted profile and save it as profile.md
                                           (the previous profile.md, if any, goes to data/profile-history/)
  python scripts/setup.py validate         check the current profile.md
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
MIN_PY = (3, 10)


def check() -> dict:
    from common import PROFILE, ROOT
    claude = shutil.which("claude") or next(
        (str(p) for p in [Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")]
         if p.exists()), None)
    system = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(platform.system(), platform.system())
    folder = str(ROOT)
    notes = []
    if sys.version_info < MIN_PY:
        notes.append(f"Python {platform.python_version()} is too old: install Python 3.10 or newer.")
    if not claude:
        notes.append("The claude command isn't on PATH, so the web page's Desk and scheduled runs can't start Claude.")
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        how = {"macOS": "brew install poppler", "Windows": "it comes with Git for Windows, or install poppler",
               }.get(system, "sudo apt install poppler-utils (or your package manager's poppler package)")
        notes.append("pdftotext isn't installed. Optional but recommended: new papers often have no arXiv HTML "
                     f"version for a day or two, and without it Claude only sees their abstract ({how}).")
    if system == "macOS" and any(f"/{d}/" in folder + "/" for d in ("Documents", "Desktop", "Downloads")):
        notes.append("This folder is inside Documents, Desktop or Downloads. macOS blocks background jobs "
                     "from those folders, so a scheduled run would fail. To schedule runs, move the folder "
                     "(for example to ~/daily-paper) or give Python Full Disk Access.")
    return {"os": system, "os_version": platform.release(), "python": platform.python_version(),
            "python_ok": sys.version_info >= MIN_PY, "python_path": sys.executable,
            "claude": claude, "pdftotext": pdftotext, "folder": folder, "profile_exists": PROFILE.exists(),
            "semantic_scholar_key": bool(os.environ.get("S2_API_KEY")), "notes": notes}


def summarize(raw: str) -> dict:
    import profile_store as prof
    s = prof.parse_struct(raw)
    c = s["config"]
    return {"topics": [f"{t['name']} ({t['weight']}, {len(t['keywords'])} keywords)" for t in s["topics"]],
            "arxiv_categories": c.get("arxiv_categories"), "papers_per_issue": c.get("papers_per_issue"),
            "depth": c.get("depth"), "exclude": len(s.get("exclude") or []),
            "watchlist_authors": len(s.get("authors") or []), "watchlist_labs": len(s.get("labs") or [])}


def validate(raw: str) -> tuple[list[str], list[str]]:
    import profile_store as prof
    errs, warns = prof.check_raw(raw)
    if "## Learned preferences" not in raw:
        errs.append("the '## Learned preferences' section is missing (Claude writes what it learns there)")
    return errs, warns


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "check":
        print(json.dumps(check(), indent=1))
        return
    if sys.version_info < MIN_PY:
        raise SystemExit(f"Python {platform.python_version()} is too old: install Python 3.10 or newer.")
    import profile_store as prof
    from common import PROFILE
    if cmd == "validate":
        if not PROFILE.exists():
            raise SystemExit("no profile.md yet")
        raw = PROFILE.read_text(encoding="utf-8")
    elif cmd == "install" and len(sys.argv) > 2:
        raw = Path(sys.argv[2]).read_text(encoding="utf-8")
    else:
        raise SystemExit(__doc__)
    errs, warns = validate(raw)
    out = {"ok": not errs, "errors": errs, "warnings": warns}
    if not errs:
        out["summary"] = summarize(raw)
        if cmd == "install":
            prof.save(raw)
            out["saved"] = str(PROFILE)
    print(json.dumps(out, indent=1))
    if errs:
        sys.exit(1)


if __name__ == "__main__":
    main()
