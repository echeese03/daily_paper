---
name: daily-paper
description: Compile "The Daily Paper", a personal digest of significant new research papers (arXiv, plus Hugging Face Daily Papers for ML) ranked against the user's profile.md, with summaries, key results, real figures, and why each paper matters. Also answers the user's ratings, comments and questions left on past issues and learns from them, and builds an issue from a friend's shared guide (import mode). Use when the user runs /daily-paper, asks for today's papers or the daily paper, or asks Claude to respond to or process their paper feedback.
argument-hint: "[respond | import <guide file or id>] [--papers N] [--depth skim|medium|deep] [--date YYYY-MM-DD]"
allowed-tools: Bash(python scripts/*), Bash(python3 scripts/*), Read, Write, Edit, Glob, Grep, WebFetch, WebSearch
---

# The Daily Paper

Run everything from the project root (the folder containing `profile.md`). The scripts only use the Python standard library (Python 3.10 or newer).

**`python` or `python3`.** Commands below are written `python scripts/...`. On macOS and many Linux systems only `python3` exists: if the first command fails with "command not found" (or runs Python 2), use `python3 scripts/...` for every command for the rest of the run. Both forms are pre-approved.

If `profile.md` doesn't exist, or still contains the `<!-- TEMPLATE:` comment, stop and tell the user to run `/daily-paper-setup` first.

Arguments: `$ARGUMENTS`
- `respond` (or `feedback`): **respond-only mode**. Do steps 1–2 only and stop. Do not fetch or write an issue.
- `--papers N`, `--depth skim|medium|deep`, `--date YYYY-MM-DD`: override `profile.md` for this run.
- `import <guide file or guide id>`: **import mode**. Build a new issue from a friend's shared guide. Follow "Import mode" at the end of this file *instead of* steps 1–4; it reuses parts of steps 5–7.
- Nothing: the full run, steps 1–7.

**Usage marks.** Each step begins with a `python scripts/usage.py mark …` command. The command does nothing by itself: it only shows up in Claude Code's log of this session, and `usage.py report` splits the log at these marks to show what each step and each paper cost. Run every mark exactly as written, as its own command or chained with `&&` before that step's first command. Never skip one, or the step's cost is counted in the step before it.

Temporary files you write (responses, paper entries, the note) go in `data/tmp/`. Use only `python scripts/…` commands in Bash: runs started from the web page allow nothing else (no `rm`, `cat`, `ls`; use Read, Glob and Grep instead).

If the user gives feedback in chat ("#3 was great", "fewer theory papers"), record it first with
`python scripts/feedback.py add --issue <issue key> [--paper <id>] [--rating N] --text "<their words>"`,
then handle it like any other feedback.

## 1. Read the feedback

```
python scripts/usage.py mark start --mode full      (respond-only mode: --mode respond)
python scripts/feedback.py pending
```
This imports any ratings typed into `archive/*/daily-paper.md` and lists every open item: comments, questions and ratings that have no response yet. Each item shows the issue, the paper, the user's text, and the path to the paper's full text.

## 2. Respond to it and learn from it (always, before anything else)

Every open item gets a response. Unanswered items must never be carried into a new issue.

If there are open items, start with `python scripts/usage.py mark feedback`. If a question needs you to read a paper, run `python scripts/usage.py mark feedback --item <feedback id>` first, so the cost of that answer shows up on its own.

- **Questions about a paper**: answer from the paper itself. Read `data/papers/<id>/paper.txt` (run `python scripts/paper.py <id>` if it is missing). Quote or cite the section. If the paper does not say, answer "the paper doesn't report that" and do not guess. Keep it to 2–6 sentences.
- **Relevance or taste feedback** ("not relevant", "more like this", "too theoretical", a rating): say what you understood and what you will change. Ratings of 4–5 and 1–2 are signal; 3 is mostly neutral. A rating with no text gets an empty `text` (an acknowledgement), unless a pattern across ratings is worth telling the user about.
- **Feedback about the issue itself** (length, depth, format): apply it to `profile.md` config or to how you write, and say so.

**Shared issues teach nothing.** Items that `pending` marks `SHARED ISSUE` are on an issue built from a friend's guide. Answer their questions and acknowledge their ratings as usual, but never let them change `profile.md` or Learned preferences, and give them no `changes`. `respond` refuses changes on them, and `stats` already leaves them out. The paper selection was the friend's, so the user's reaction to it isn't a signal about their own feed.

**Learning.** Edit `profile.md` with the Edit tool (not a Python one-liner or heredoc: those aren't pre-approved and get denied):
- Update the `## Learned preferences` section. Write short, dated, concrete bullets, for example `- 2026-12-15: wants experimental results; skip simulation-only studies unless the sim-to-real gap is the point (from rating 2 on 2612.xxxxx)`. Merge or replace bullets that are out of date, and keep the section under about 25 bullets.
- Change the user-authored sections (topic weights, keywords, exclude list, config) **only** when the user explicitly asked for it ("stop showing me theory papers", "6 is too many"). Say in the response exactly what you changed.
- `python scripts/feedback.py stats` shows average ratings by topic and tag. Use it to see patterns across several ratings.

Record all responses at once. Write them to `data/tmp/responses.json`:
```json
[{"feedback_id": "fb-…", "text": "reply shown under their comment", "changes": ["profile: added keyword 'in vivo' to the Gene editing topic"]}]
```
```
python scripts/feedback.py respond <file>
```
Replies show up immediately under the user's comment on the original issue page (if the server is running). Replies to anything with text are also collected into the next issue's "Replies to your notes" section.

**In respond-only mode, stop here:** run `python scripts/issue.py cleanup && python scripts/usage.py mark report && python scripts/usage.py report`, then tell the user in a few lines what you answered, what you changed in the profile, and the usage line it printed.

## 3. Fetch candidates

```
python scripts/usage.py mark fetch && python scripts/fetch.py [--date D]
```
**Give this Bash call `timeout: 600000` (10 minutes).** The fetch can be slow on some networks (arXiv's API sometimes takes minutes). It prints its progress and timings to stderr.
- Run it **once**. If Claude Code moves it to the background, wait for that same task to finish and read its output. Never start a second `fetch.py` while one is running: they would write the same files.
- If it fails (an error, not slowness), run it once more. If it fails again, stop and report the error (see "When something goes wrong").

It prints counts and writes `data/candidates/<date>.txt`: around 60 papers with abstracts and signals (Hugging Face upvotes, org, code, watchlist authors, Semantic Scholar h-index, the venue if the paper appeared in a journal or conference, and a `labs:` line with the 1–3 main institutions from OpenAlex). Papers come from arXiv, Hugging Face Daily Papers and, through OpenAlex, new papers in the venues listed under `venues:` in `profile.md`. A venue paper that has an arXiv copy is listed under its arXiv id. One that doesn't has an OpenAlex id (`W…`) and says `not on arXiv` with where to read it. OpenAlex and Semantic Scholar are best effort: if either is down the listing just lacks those signals. A long listing is split into `<date>.part2.txt`, `<date>.part3.txt` and so on; the printed `listing` names every part. Read each part whole, with one plain Read per file (no offset or limit), and read all of them before ranking. Papers that were in an earlier issue, including one from earlier today, are already left out.

## 4. Rank (your judgment, not the pre-filter score)

`python scripts/usage.py mark rank`

Read `profile.md` in full: About me, interests, notes, "What significant means to me", and above all **Learned preferences**. For each candidate, judge:
- **Relevance (1–10)**: fit to the profile, with learned preferences counting more than keywords.
- **Significance (1–10)**: how large and new the result is, whether it changes what is practical, the quality of evidence (real-world results, ablations, scale), open release, and credibility signals. Hugging Face upvotes and a known lab are hints, not proof. Penalize incremental benchmark tweaks, surveys and position papers.

Pick `papers_per_issue` papers (or `--papers`) with the highest combined score, ranking significance slightly above relevance. **Balance the issue**: when the candidates allow it, cover more than one of the user's high-weight topics and do not let one subtopic fill more than half the issue. If nothing clears the bar, it is fine to publish fewer papers. Say so in the editor's note.

## 5–6. Read and write each pick, one paper at a time

First fetch all picks at once (still part of ranking):
```
python scripts/paper.py <id1> <id2> …
```
For each paper this prints an outline: sections with the line numbers they start on in `data/papers/<id>/paper.txt`, and every figure with its id and **verbatim caption**. Read using the line offsets:
- `skim`: abstract, intro, conclusion.
- `medium`: abstract, intro, the main results section(s), conclusion.
- `deep`: the whole paper body (appendix only as needed).

For arXiv papers the outline also prints the paper's own **authors/affiliations** block: use it for `labs`.

If arXiv has no HTML version yet, `paper.py` extracts the text from the PDF instead (when `pdftotext` is installed) and says so: read it the same way, with no figures, and check numbers carefully because tables can come out garbled. If it prints **NO FULL TEXT**, replace the paper with the next-best candidate unless it is clearly the most important paper of the day; if you keep it, write it from the printed abstract and say in `caveats` that only the abstract was available. Never WebFetch an arXiv PDF: they are often over WebFetch's 10 MB limit.

A paper that isn't on arXiv (`W…` id) gets no text file. `paper.py` prints its venue, its labs, its abstract and either an open-access link (read it with WebFetch; if that fails, treat the paper as abstract-only) or "not open access". For a paper that isn't open access, write the entry from the abstract alone, keep the depth modest, and say in `caveats` that only the abstract was available. Such papers have no figures.

Start the issue with `python scripts/issue.py new <date>` (the date `fetch.py` printed). It prints **`ISSUE KEY: …`**: the date for the day's first issue, or `<date>-2`, `<date>-3` … when there is already an issue today. Earlier issues are never overwritten, so there is nothing to ask the user. Use that key, written `<key>` below, everywhere from here on. Then, **for each pick in the order it should appear**, do all of this before moving to the next paper:
1. `python scripts/usage.py mark paper --paper <id>`
2. Read it (offsets above).
3. Write its entry to `data/tmp/paper-<id>.json` (one paper object, schema below).
4. `python scripts/issue.py add-paper <key> data/tmp/paper-<id>.json`. This checks required fields and figure ids now, while the paper is fresh. If it refuses, fix the entry and run it again.

When all papers are added:
```
python scripts/usage.py mark editorial
```
Write the editor's note (2–3 sentences: the day's theme, or the one paper to read if you read nothing else) to `data/tmp/note.txt` and run `python scripts/issue.py set-note <key> data/tmp/note.txt`. `python scripts/issue.py show <key>` lists what's in the issue.

The issue is stored in `data/issues/<key>.json`. Each paper entry looks like this:
```json
  {
    "id": "2612.21549",
    "title": "exact paper title",
    "labs": ["NVIDIA", "UC Berkeley"],
    "tags": ["short topic tag", "method tag"],
    "scores": {"relevance": 8, "significance": 7},
    "tldr": "One sentence: what they did and the headline result.",
    "summary": "~120 words (skim ~60, deep ~200). Problem, approach, result. Plain language; define jargon once.",
    "key_results": ["3 bullets (deep: up to 5), each a concrete finding with the paper's numbers and what they're compared against"],
    "why_you": "2–4 sentences tied to specific profile interests, About me, or learned preferences.",
    "why_future": "2–4 sentences: what this could change in technology if it holds up; be measured.",
    "caveats": "Limits, missing baselines, sim-only, small n, unreleased code… (1–3 sentences).",
    "figures": [{"id": "S6.F3", "note": "What to look at in the figure, in your words, grounded in the paper."}]
  }
```
`title`, `authors`, `links`, `topics` and signals are filled in from the candidates file when you leave them out. Add `"links": {"code": "…"}` if you found a code link in the paper.

**`labs`**: the 1–3 main labs the work comes from: universities, companies or institutes, with the one that contributed the most authors (or the senior author) first. Take them from the paper's own author block when it states them, using the common short name ("UC Berkeley", "Google DeepMind", "NVIDIA", "Tsinghua University"). A specific lab inside a company is fine when the paper names it ("Meta Superintelligence Labs"). Leave `labs` out to use the candidate listing's `labs:` line as it is, which suits most papers. Write it yourself when the paper says something different or the listing has no `labs:` line. Never guess: if neither the paper nor the listing names an institution, leave `labs` out. Each lab is shown as a link to its homepage, found through OpenAlex when the page is rendered.

**`venue`** (optional): the venue comes from OpenAlex or Semantic Scholar. Set it yourself only when the arXiv comment states an acceptance the metadata doesn't show yet (`"venue": "ICRA 2027"`).

**Accuracy rules (non-negotiable):**
- Every number in `tldr`, `key_results`, `summary` and figure notes must appear in the paper text you read, with the same comparison and conditions. Do not round in a way that changes meaning, mix up metrics, or attach a number to the wrong baseline. If a claim is only in the abstract, that is fine, but keep the abstract's hedging.
- Do not overstate. "Matches GPT-x on benchmark Y" is not "beats GPT-x". Simulation-only results must be described as such.

**Figures:** include 0–2 real figures per paper when they show a key result well: a results plot, a clear comparison, a striking qualitative example. Skip architecture diagrams unless the architecture *is* the contribution, and skip figures that need the paper's context to make sense.
- Use only figure ids that `paper.py` listed with at least one image (not `none x0`).
- The caption shown to the reader is the paper's own caption, inserted by `render.py`; you cannot change it. Your `note` appears separately, labelled "Why this figure". Base the note only on the caption and the text around it: say what the axes, panels or colours show according to the paper and what the takeaway is. Never describe values you cannot confirm from the text.

## 7. Render and report

```
python scripts/usage.py mark render && python scripts/render.py <key>
```
This writes `site/<key>.html`, `archive/<date>/daily-paper.md` (`daily-paper-2.md` for a second issue that day) and `site/index.html`, downloads the figures, attaches replies, and marks the papers as seen. If it fails because of a figure id, fix the entry (choose a listed id or drop the figure), re-run `issue.py add-paper`, and render again. Don't work around the check.

Then write the usage report:
```
python scripts/usage.py mark report && python scripts/usage.py report
```
It saves `archive/<date>/usage-<time>-full.md` (and `.json`) and prints a one-line total with the split by step. Runs started from the web page get their report from the server instead, and the command says so.

Run `python scripts/issue.py cleanup` to delete the temp files. Finish with a short report: the paths, `http://localhost:<server_port>/<key>.html` (port from `profile.md`, 8787 by default), the titles with one line each, how many feedback items you answered, and the usage line. If the server isn't running, remind the user: `python scripts/serve.py` (needed to rate and comment from the page).

## Import mode: a friend's guide, written for this reader

A guide lists the papers a friend picked for one of their issues, the figures worth showing and the friend's takeaways. You build it as a **new, separate issue** for *this* user. The selection is the friend's; the commentary is yours, written for this user's profile.

**An import only ever adds.** Never run `feedback.py`. Never edit `profile.md`, including Learned preferences. Never touch any issue except the one `issue.py new … --guide` creates for you. Don't answer feedback or carry over replies. `render.py` already leaves the seen list, run state and replies alone for a shared issue.

1. Start and load the guide:
   ```
   python scripts/usage.py mark start --mode import
   python scripts/share.py import-guide <file> [--from NAME]     (only when given a file; prints GUIDE ID)
   python scripts/share.py show <guide id>
   ```
   If either prints `ALREADY BUILT`, stop: tell the user which issue it is and don't build it again.
2. Read `profile.md` in full, to know who you're writing for: their field, how technical they are, what they care about. There is no fetch or rank step. Include **every** paper in the guide, in the guide's order, even ones far from the profile.
3. Fetch them and start the issue (the date is today's):
   ```
   python scripts/usage.py mark rank
   python scripts/paper.py <id1> <id2> …
   python scripts/issue.py new <today> --guide <guide id>
   ```
   Use the `ISSUE KEY` it prints. It is always a fresh slot; never use another issue's key.
4. For each paper, as in steps 5–6: `python scripts/usage.py mark paper --paper <id>`. Read it at the profile's depth, write the entry to `data/tmp/paper-<id>.json` and run `issue.py add-paper <key> …`. The accuracy rules apply in full. The sharer's TL;DR, takeaways and caveats are **hints, not sources**: use a number only if you find it in the paper with the same comparison, and say it in your own words.
   - **Figures:** use the guide's figure ids when `paper.py` lists them with an image, in the guide's order, and write your own `note` from the caption and text. If a listed id has no image, skip it, or pick a better one by the usual rules.
   - **`summary` and `tldr`:** pitch them at this reader. For a paper outside their field, define the jargon, give the background a smart non-specialist needs, and prefer one clear analogy over technical detail.
   - **`why_you`:** if the paper connects to the profile's interests or learned preferences, say how, specifically. If it doesn't, say so plainly ("This is outside your usual interests: …"). Then explain why it's significant in its own field: what problem it attacks, what it changes, and why people there would care. Never invent a connection.
   - **`why_future`** and **`caveats`:** your own judgment from the paper, as usual.
   - `labs`, `venue` and links are filled in from the paper as usual. Leave `scores` out: you didn't rank these.
5. Editor's note (`python scripts/usage.py mark editorial`, then `issue.py set-note`): 2–3 sentences. Say these are papers the sharer picked (by name, if the guide gives one), what ties them together, and which one this reader should read first and why.
6. Render and report as in step 7: `python scripts/usage.py mark render && python scripts/render.py <key>`, then the usage report and `python scripts/issue.py cleanup`. Finish with the issue's URL, the titles with one line each, and which papers you flagged as outside the user's interests.

## When something goes wrong

Run commands exactly as written. Don't redirect output to a file (`> data/tmp/x.log`), pipe one script into another, or run inline Python (`python - <<EOF`, `python -c`): only plain `python scripts/...` commands are pre-approved, so those get the command denied. Edit files with the Edit and Write tools.

Runs often happen unattended (on a schedule or from the web page), so nobody can answer a question mid-run. Don't stop to ask for confirmation: make the sensible choice and mention it in the final report. If a step really can't be completed (a script keeps failing, a network source is down, a tool is blocked), stop and end with a short message that says:
1. which step failed;
2. the exact command;
3. the error or the last lines of its output;
4. what you'd suggest.

The user sees that message on the Desk and can reply to this same session to tell you how to carry on.

