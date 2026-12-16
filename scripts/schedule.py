"""Make an issue automatically, using this OS's own scheduler.

  python scripts/schedule.py install --time 07:00 [--days weekdays|daily|mon,wed,fri]
                                     [--model claude-sonnet-5-5] [--effort medium]
  python scripts/schedule.py status
  python scripts/schedule.py remove
  python scripts/schedule.py run [--mode full|respond]     what the scheduler calls

  Windows   Task Scheduler task "DailyPaper"; runs when you're logged in, and catches up
            after the computer was off or asleep at the set time.
  macOS     launchd agent ~/Library/LaunchAgents/com.dailypaper.run.plist; catches up
            after sleep (not after being switched off).
  Linux     systemd user timer daily-paper.timer (catches up after being off), or a
            crontab line where systemd isn't available.

A run uses your Claude account, the same as pressing "Make today's issue" on the Desk.
If the web page (scripts/serve.py) is running, the run is started through it so it
shows live on the Desk; otherwise it runs here and shows up there afterwards.
Output of the scheduled command goes to data/schedule.log.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, ROOT, RUNS, load_profile, read_json, utf8_stdout, write_json  # noqa: E402

CONF = DATA / "schedule.json"
LOG = DATA / "schedule.log"
SCRIPT = Path(__file__).resolve()
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WIN_TASK = "DailyPaper"
MAC_LABEL = "com.dailypaper.run"
MAC_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{MAC_LABEL}.plist"
SYSTEMD_DIR = Path.home() / ".config" / "systemd" / "user"
CRON_MARK = "# daily-paper"


def system() -> str:
    return {"Darwin": "macos", "Windows": "windows"}.get(platform.system(), "linux")


def parse_days(s: str) -> list[str]:
    s = s.strip().lower()
    if s == "weekdays":
        return DAY_NAMES[:5]
    if s in ("daily", "everyday", "every day"):
        return DAY_NAMES[:]
    days = [d.strip()[:3] for d in s.split(",") if d.strip()]
    bad = [d for d in days if d not in DAY_NAMES]
    if bad or not days:
        raise SystemExit(f"--days: use weekdays, daily, or a list like mon,wed,fri (got {s!r})")
    return [d for d in DAY_NAMES if d in days]


def parse_time(s: str) -> tuple[int, int]:
    m = re.match(r"^(\d{1,2}):(\d{2})$", s.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise SystemExit(f"--time: use 24-hour HH:MM, like 07:00 or 18:30 (got {s!r})")
    return int(m.group(1)), int(m.group(2))


def run_cmd(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, **kw)


def env_path() -> str:
    """PATH for the scheduled job: the current one plus where Claude Code installs itself,
    since schedulers start jobs with a bare PATH."""
    parts = os.environ.get("PATH", "").split(os.pathsep)
    claude = shutil.which("claude")
    extra = [str(Path(claude).parent)] if claude else []
    extra += [str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    return os.pathsep.join(dict.fromkeys(extra + parts))


# ---------------------------------------------------------------- Windows

def win_python() -> str:
    """pythonw.exe runs without a console window popping up."""
    p = Path(sys.executable)
    w = p.with_name("pythonw.exe")
    return str(w if w.exists() else p)


def win_install(h: int, m: int, days: list[str]) -> str:
    full = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday",
            "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}
    # Start tomorrow if today's time has passed, or "catch up missed runs" would fire at once.
    first = dt.date.today() + dt.timedelta(days=1 if dt.datetime.now().time() >= dt.time(h, m) else 0)
    start = f"{first.isoformat()}T{h:02d}:{m:02d}:00"
    dow = "".join(f"<{full[d]} />" for d in days)
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>The Daily Paper: make today's issue ({escape(str(ROOT))})</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start}</StartBoundary>
      <ScheduleByWeek><WeeksInterval>1</WeeksInterval>
        <DaysOfWeek>{dow}</DaysOfWeek>
      </ScheduleByWeek>
    </CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <StartWhenAvailable>true</StartWhenAvailable>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <ExecutionTimeLimit>PT3H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(win_python())}</Command>
      <Arguments>"{escape(str(SCRIPT))}" run</Arguments>
      <WorkingDirectory>{escape(str(ROOT))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    f = DATA / "tmp" / "schedule-task.xml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(xml, encoding="utf-16")
    r = run_cmd(["schtasks", "/Create", "/TN", WIN_TASK, "/XML", str(f), "/F"])
    f.unlink()
    if r.returncode:
        raise SystemExit(f"Task Scheduler refused the task: {r.stderr.strip() or r.stdout.strip()}")
    return f'Task Scheduler task "{WIN_TASK}"'


def win_remove() -> bool:
    return run_cmd(["schtasks", "/Delete", "/TN", WIN_TASK, "/F"]).returncode == 0


def win_status() -> str | None:
    r = run_cmd(["schtasks", "/Query", "/TN", WIN_TASK, "/FO", "LIST"])
    if r.returncode:
        return None
    keep = [l.strip() for l in r.stdout.splitlines() if l.split(":", 1)[0].strip() in ("Next Run Time", "Status")]
    return f'Task Scheduler task "{WIN_TASK}": ' + "; ".join(keep)


# ---------------------------------------------------------------- macOS

def mac_install(h: int, m: int, days: list[str]) -> str:
    wd = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": MAC_LABEL,
        "ProgramArguments": [sys.executable, str(SCRIPT), "run"],
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": [{"Weekday": wd[d], "Hour": h, "Minute": m} for d in days],
        "EnvironmentVariables": {"PATH": env_path()},
        "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG),
    }
    MAC_PLIST.parent.mkdir(parents=True, exist_ok=True)
    mac_remove()
    with open(MAC_PLIST, "wb") as fh:
        plistlib.dump(plist, fh)
    r = run_cmd(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(MAC_PLIST)])
    if r.returncode:
        raise SystemExit(f"launchctl couldn't load {MAC_PLIST}: {r.stderr.strip()}")
    return f"launchd agent {MAC_LABEL}"


def mac_remove() -> bool:
    run_cmd(["launchctl", "bootout", f"gui/{os.getuid()}/{MAC_LABEL}"])
    if MAC_PLIST.exists():
        MAC_PLIST.unlink()
        return True
    return False


def mac_status() -> str | None:
    if not MAC_PLIST.exists():
        return None
    loaded = run_cmd(["launchctl", "print", f"gui/{os.getuid()}/{MAC_LABEL}"]).returncode == 0
    return f"launchd agent {MAC_LABEL} ({'loaded' if loaded else 'file present but not loaded'})"


# ---------------------------------------------------------------- Linux

def has_systemd_user() -> bool:
    return bool(shutil.which("systemctl")) and run_cmd(["systemctl", "--user", "show-environment"]).returncode == 0


def linux_install(h: int, m: int, days: list[str]) -> str:
    linux_remove()
    if has_systemd_user():
        SYSTEMD_DIR.mkdir(parents=True, exist_ok=True)
        (SYSTEMD_DIR / "daily-paper.service").write_text(f"""[Unit]
Description=The Daily Paper: make today's issue
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory={ROOT}
Environment="PATH={env_path()}"
ExecStart="{sys.executable}" "{SCRIPT}" run
""", encoding="utf-8")
        dow = ",".join(d.capitalize() for d in days)
        (SYSTEMD_DIR / "daily-paper.timer").write_text(f"""[Unit]
Description=The Daily Paper schedule

[Timer]
OnCalendar={dow} *-*-* {h:02d}:{m:02d}:00
Persistent=true

[Install]
WantedBy=timers.target
""", encoding="utf-8")
        for args in (["daemon-reload"], ["enable", "--now", "daily-paper.timer"]):
            r = run_cmd(["systemctl", "--user", *args])
            if r.returncode:
                raise SystemExit(f"systemctl --user {' '.join(args)} failed: {r.stderr.strip()}")
        return "systemd user timer daily-paper.timer"
    if not shutil.which("crontab"):
        raise SystemExit("Neither systemd (user) nor crontab is available, so there's no scheduler to use.")
    cron_dow = ",".join(str((DAY_NAMES.index(d) + 1) % 7) for d in days)
    line = (f'{m} {h} * * {cron_dow} cd "{ROOT}" && PATH="{env_path()}" "{sys.executable}" '
            f'"{SCRIPT}" run >> "{LOG}" 2>&1 {CRON_MARK}')
    cur = run_cmd(["crontab", "-l"]).stdout
    new = "".join(l + "\n" for l in cur.splitlines() if CRON_MARK not in l) + line + "\n"
    r = subprocess.run(["crontab", "-"], input=new, text=True, capture_output=True)
    if r.returncode:
        raise SystemExit(f"crontab refused the line: {r.stderr.strip()}")
    return "crontab line"


def linux_remove() -> bool:
    removed = False
    if (SYSTEMD_DIR / "daily-paper.timer").exists():
        run_cmd(["systemctl", "--user", "disable", "--now", "daily-paper.timer"])
        for n in ("daily-paper.timer", "daily-paper.service"):
            (SYSTEMD_DIR / n).unlink(missing_ok=True)
        run_cmd(["systemctl", "--user", "daemon-reload"])
        removed = True
    if shutil.which("crontab"):
        cur = run_cmd(["crontab", "-l"]).stdout
        if CRON_MARK in cur:
            new = "".join(l + "\n" for l in cur.splitlines() if CRON_MARK not in l)
            subprocess.run(["crontab", "-"], input=new, text=True, capture_output=True)
            removed = True
    return removed


def linux_status() -> str | None:
    if (SYSTEMD_DIR / "daily-paper.timer").exists():
        r = run_cmd(["systemctl", "--user", "list-timers", "daily-paper.timer", "--no-pager"])
        return "systemd user timer daily-paper.timer\n" + r.stdout.strip()
    if shutil.which("crontab") and CRON_MARK in run_cmd(["crontab", "-l"]).stdout:
        return "crontab line (see crontab -l)"
    return None


OS = {"windows": (win_install, win_remove, win_status),
      "macos": (mac_install, mac_remove, mac_status),
      "linux": (linux_install, linux_remove, linux_status)}


# ---------------------------------------------------------------- the scheduled run

def log(msg: str) -> None:
    line = f"{dt.datetime.now().astimezone().isoformat(timespec='seconds')} {msg}"
    if sys.stdout is not None:
        print(line, flush=True)
    if sys.stdout is None or not sys.stdout.isatty():  # pythonw / launchd: also keep a file
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def run(mode: str) -> None:
    conf = read_json(CONF, {})
    opts = {"mode": mode, "model": conf.get("model", ""), "effort": conf.get("effort", "")}
    port = load_profile()["config"]["server_port"]
    base = f"http://127.0.0.1:{port}"
    try:
        urllib.request.urlopen(base + "/api/status", timeout=5).read()
        server_up = True
    except Exception:
        server_up = False
    if server_up:  # the web page is running: start it there so it's live on the Desk
        req = urllib.request.Request(base + "/api/runs", data=json.dumps(opts).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                log(f"started run {json.load(r).get('id')} through the web page at {base}")
        except urllib.error.HTTPError as e:
            log(f"the web page at {base} didn't start the run: {e.read().decode(errors='replace')[:300]}")
        return
    import runs
    mgr = runs.RunManager()
    meta = mgr.start(opts)
    rid = meta["id"]
    log(f"started run {rid}")
    deadline = time.monotonic() + 3 * 3600
    while time.monotonic() < deadline:
        time.sleep(5)
        m = read_json(RUNS / rid / "meta.json", {})
        if m.get("status") not in (None, "running"):
            break
    else:
        mgr.stop(rid)
    time.sleep(3)  # let the run thread finish its usage report
    m = read_json(RUNS / rid / "meta.json", {})
    log(f"run {rid} {m.get('status')}" + (f": {m['problem']}" if m.get("problem") else "")
        + (f" (issue {m['issue_date']})" if m.get("issue_date") else ""))


def main() -> None:
    if sys.stdout is not None:
        utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install")
    i.add_argument("--time", default="07:00")
    i.add_argument("--days", default="weekdays")
    i.add_argument("--model", default="")
    i.add_argument("--effort", default="")
    sub.add_parser("status")
    sub.add_parser("remove")
    r = sub.add_parser("run")
    r.add_argument("--mode", default="full", choices=["full", "respond"])
    a = ap.parse_args()
    install, remove, status = OS[system()]

    if a.cmd == "install":
        import runs
        if a.model not in runs.MODELS:
            raise SystemExit(f"--model: one of {', '.join(m for m in runs.MODELS if m)} (or leave it out)")
        if a.effort not in runs.EFFORTS:
            raise SystemExit(f"--effort: one of {', '.join(e for e in runs.EFFORTS if e)} (or leave it out)")
        if not runs.claude_exe():
            raise SystemExit("Can't find the claude command. Install Claude Code first, then run this again.")
        h, m = parse_time(a.time)
        days = parse_days(a.days)
        what = install(h, m, days)
        write_json(CONF, {"time": f"{h:02d}:{m:02d}", "days": days, "model": a.model, "effort": a.effort,
                          "installed_as": what, "installed": dt.datetime.now().isoformat(timespec="seconds")})
        print(f"Scheduled: {', '.join(d.capitalize() for d in days)} at {h:02d}:{m:02d} "
              f"(this computer's time zone), as {what}.")
        print("The computer needs to be on (or asleep) and you logged in; a run that was missed "
              "while it was off happens at the next chance where the OS supports it.")
    elif a.cmd == "remove":
        gone = remove()
        CONF.unlink(missing_ok=True)
        print("Schedule removed." if gone else "No schedule was installed.")
    elif a.cmd == "status":
        s = status()
        conf = read_json(CONF, {})
        if not s:
            print("No schedule installed. Add one with: python scripts/schedule.py install --time 07:00")
        else:
            if conf:
                print(f"{', '.join(d.capitalize() for d in conf['days'])} at {conf['time']}"
                      + (f", model {conf['model']}" if conf.get("model") else "")
                      + (f", effort {conf['effort']}" if conf.get("effort") else ""))
            print(s)
    else:
        try:
            run(a.mode)
        except Exception as e:
            log(f"scheduled run failed to start: {e}")
            raise


if __name__ == "__main__":
    main()
