# The Daily Paper

A [Claude Code](https://claude.com/claude-code) skill that writes you a daily digest of significant new research, ranked against **your** interests and refined by your feedback.

Each issue picks a handful of new papers from arXiv (plus Hugging Face Daily Papers for machine learning), reads them, and writes a summary, key results with numbers, why the paper matters to you, why it matters for the field, and caveats. Real figures from the paper appear with their original captions. You rate and comment in the browser, and Claude learns your taste from that.

It runs on your own computer (Windows, macOS or Linux) with your own Claude account. Your profile, issues and feedback stay in the folder and are never committed.

## What you need

- **Claude Code**, signed in with a Claude plan (Pro, Max, Team or Enterprise) or an Anthropic API key. Install it from [claude.com/claude-code](https://claude.com/claude-code):
  - macOS / Linux: `curl -fsSL https://claude.ai/install.sh | bash`
  - Windows (PowerShell): `irm https://claude.ai/install.ps1 | iex`
- **Python 3.10 or newer.** The scripts use only the standard library, so there is nothing to `pip install`.
  - macOS: `brew install python`, or the installer from [python.org](https://www.python.org/downloads/). The command is `python3`.
  - Windows: the installer from [python.org](https://www.python.org/downloads/). Tick **"Add python.exe to PATH"**. The command is `python`.
  - Linux: usually installed already; otherwise `sudo apt install python3` (Debian/Ubuntu) or `sudo dnf install python3` (Fedora). The command is `python3`.
- **git**, to clone the repo (or download it as a ZIP from GitHub).

Check with `python3 --version` (or `python --version` on Windows) and `claude --version`.

## Set up (about 5 minutes)

```bash
git clone https://github.com/echeese03/daily_paper.git
cd daily_paper
claude
```

Then, inside Claude Code:

```
/daily-paper-setup
```

Claude checks your Python and Claude Code installs and asks a few questions:
- what you do;
- what you want to follow, and what matters most;
- what to skip;
- whose work to watch;
- how many papers you want and how deep;
- whether to make issues automatically.

From your answers it writes `profile.md`: your topics with weights and search keywords, the arXiv categories to pull from, exclusions, a watchlist, and what "significant" means to you. You confirm the draft before it's saved.

Prefer to do it by hand? Copy `profile.example.md` to `profile.md` and replace the placeholders. Delete its "TEMPLATE" comment when you're done; `/daily-paper` won't run while the comment is there.

> **macOS:** if you plan to schedule issues, clone the repo somewhere outside Documents, Desktop and Downloads (for example `~/daily_paper`). macOS blocks background jobs from reading those folders.

## Make an issue

In Claude Code, in this folder:

| Command | What it does |
|---|---|
| `/daily-paper` | Answer your open comments, then fetch, rank, read and write today's issue (10–20 minutes) |
| `/daily-paper respond` | Only answer your comments and questions and update your profile |
| `/daily-paper --papers 8 --depth deep` | One-off overrides of `profile.md` |

A second issue on the same day doesn't replace the first. It becomes "2nd issue of the day", and it skips papers already featured.

## Read, rate and comment in the browser

```bash
python3 scripts/serve.py        # Windows: python scripts/serve.py
```

Open **http://localhost:8787**. The page only listens on your own computer. To use another port, set `server_port` in `profile.md` or pass `--port 8790`.

| Page | What's there |
|---|---|
| **Latest** / **All issues** | The issues. Rate papers (stars) and leave comments or questions under each one; Claude answers them on its next run |
| **Desk** | Buttons to make an issue or just answer feedback, with papers, depth, model and effort options. Shows a live log with a Stop button, and the comments still waiting for a reply. When a run fails or ends without an issue, it shows what went wrong, and you can **reply to Claude** in the same session or start over |
| **Profile** | Edit `profile.md` as a form or as raw text. Each save keeps the old version in `data/profile-history/` |
| **Usage** | Cost of each run, split by step and by paper, plus what filled the context and the most expensive calls |

Runs from the Desk run `claude -p "/daily-paper …"` in this folder with your Claude account. They pre-approve only the skill's own tools: `python scripts/*`, reading and editing files here, web fetch and web search. Only one run happens at a time.

Without the server you can still open `site/index.html` directly; the pages are then read-only. You can also rate in `archive/<date>/daily-paper.md` (fill in "Your rating") or just tell Claude in chat ("#3 was great, fewer theory papers please").

## Make issues automatically

`/daily-paper-setup` can do this for you, or:

```bash
python3 scripts/schedule.py install --time 07:00 --days weekdays    # or daily, or mon,wed,fri
python3 scripts/schedule.py status
python3 scripts/schedule.py remove
```

The time is your computer's local time, 24-hour. Add `--model claude-sonnet-5-5` and/or `--effort medium` to pick the model and effort. Each OS's own scheduler runs it:

| OS | Scheduler | If the computer was off at that time |
|---|---|---|
| Windows | Task Scheduler task "DailyPaper" (runs while you're logged in, with no window) | Runs at the next chance |
| macOS | launchd agent `~/Library/LaunchAgents/com.dailypaper.run.plist` | Runs after waking from sleep; skipped if it was switched off |
| Linux | systemd user timer `daily-paper.timer`, or a crontab line without systemd | systemd catches up; cron skips it |

The computer must be on (or asleep) and you must be logged in. On Linux, `loginctl enable-linger $USER` lets the timer run while you're logged out.

If the web page is running, a scheduled run starts through it, so you can watch it on the Desk. Otherwise it runs in the background and shows up on the Desk afterwards. Messages from the scheduler go to `data/schedule.log`.

## What it costs

Every run uses your Claude plan's usage, or API credits with an API key. Each run writes a usage report: `archive/<date>/usage-<time>-<mode>.md`, and the **Usage** page. The report prices every API call at list prices and splits the total by step and by paper. On a subscription those figures aren't charges, but they show what's expensive. To spend less:
- pick fewer papers or `depth: skim`;
- lower `max_candidates_for_review`;
- choose a smaller model or lower effort on the Desk or in the schedule.

## How it learns

- `profile.md` is yours to edit. Claude reads all of it when ranking, including the free-text notes under each topic and the **About me** section.
- Claude maintains only the `## Learned preferences` section, based on your ratings and comments. It changes your own sections only when you explicitly ask, and every reply says what changed.
- Open comments are always answered before a new issue is written. Replies appear under your comment on the original page. Recent replies are also collected in the next issue's "Replies to your notes".

## Figures

Figures come from the paper's arXiv HTML version. Claude picks a figure by its id, and `render.py` inserts the paper's own caption word for word. Claude's explanation appears separately, labelled "Why this figure". A figure id that doesn't exist stops the render, so captions can't be made up.

## Troubleshooting

- **`python` not found** (macOS/Linux): use `python3` everywhere. The skill switches by itself.
- **"There's no profile.md yet"**: run `/daily-paper-setup`.
- **Fetching is slow**: `python3 scripts/fetch.py` prints how long each source takes. If a host's IPv6 route is broken, the fetch notices and switches that host to IPv4. You can also force IPv4 for every host with the environment variable `DAILY_PAPER_IPV4=1`. Large categories (cs.LG, cs.CV) make fetching and ranking slower; narrower categories help.
- **Semantic Scholar rate limits**: set `S2_API_KEY` to a free key from [semanticscholar.org/product/api](https://www.semanticscholar.org/product/api).
- **A run failed**: on the Desk, open the run to see what went wrong, then reply to Claude to fix it or start over. Raw logs are in `data/runs/<id>/`.
- **A scheduled run didn't happen**: run `python3 scripts/schedule.py status` and check `data/schedule.log`. On macOS, check that the folder isn't inside Documents, Desktop or Downloads.

## Layout

```
profile.example.md           profile template (yours is profile.md, created by setup; not committed)
.claude/skills/daily-paper/        the skill: pipeline instructions for Claude
.claude/skills/daily-paper-setup/  first-time setup interview
scripts/fetch.py             arXiv + Hugging Face Daily Papers + Semantic Scholar → candidates
scripts/paper.py             full text + figures (verbatim captions) from arXiv HTML
scripts/issue.py             builds the issue one paper at a time (validates figure ids)
scripts/render.py            issue JSON → site/<date>.html, archive/<date>/daily-paper.md, page shells
scripts/feedback.py          feedback store CLI (pending / respond / add / stats)
scripts/serve.py             local web page + API (feedback, runs, profile, usage)
scripts/runs.py              runs from the Desk: launch claude headless, live progress, stop, reply
scripts/schedule.py          automatic issues via Task Scheduler / launchd / systemd / cron
scripts/setup.py             checks and profile install for /daily-paper-setup
scripts/usage.py             usage marks + reports;  scripts/pricing.json: list prices
scripts/profile_store.py     profile.md ⇄ form fields
templates/                   page templates, CSS and JS

Created as you use it (all git-ignored):
data/issues/                 issue content (JSON, source of truth)
data/feedback.jsonl          your ratings and comments;  data/responses.jsonl: Claude's replies
data/runs/                   run logs (raw stream, progress, meta)
archive/<date>/              daily-paper.md + usage reports for that day
site/                        the generated web pages
```
