---
name: daily-paper-setup
description: First-time setup for The Daily Paper. Checks this computer (Python, Claude Code), interviews the user about their field and interests, writes their profile.md (topics with weights and keywords, arXiv categories, exclusions, watchlist, what "significant" means, issue settings), and optionally schedules automatic issues. Use when the user runs /daily-paper-setup, when profile.md doesn't exist yet, or when they want to redo their profile from scratch.
argument-hint: "[redo]"
allowed-tools: Bash(python scripts/*), Bash(python3 scripts/*), Read, Write, Glob
---

# Set up The Daily Paper

You're helping someone who just cloned this project make it theirs. The result is a `profile.md` that `/daily-paper` ranks papers against, so its quality decides how good every issue is. Be friendly and brisk: the whole setup should take a few minutes and only a few rounds of questions.

Work from the project root. Commands are written `python scripts/...`; if `python` isn't found (common on macOS and Linux), use `python3 scripts/...` for every command from then on. Both are pre-approved; nothing else in Bash is.

## 1. Check the computer

```
python scripts/setup.py check
```

- `python_ok: false`: stop. Tell them to install Python 3.10 or newer (macOS: `brew install python` or python.org; Windows: python.org, ticking "Add python.exe to PATH"; Linux: their package manager), then run `/daily-paper-setup` again.
- `claude: null`: Claude Code works in this session but isn't on PATH, so the web page's run buttons and schedules can't find it. Say so and continue; it only matters for those two features.
- `pdftotext: null`: recommend installing it (the note gives the command for their system). It lets Claude read new papers that arXiv hasn't converted to HTML yet; without it those papers are abstract-only. Continue either way.
- Pass on any `notes` in plain words.
- `profile_exists: true` and the argument isn't `redo`: read `profile.md` and ask (AskUserQuestion) whether to **start over** (the current file is kept in `data/profile-history/`), **adjust** it (ask what to change, edit just that, then go to step 5), or **leave it** (stop). If it still contains the template's "TEMPLATE:" comment, it was never filled in: treat it as starting over.

## 2. Ask about them (one message, free text)

Ask these together in a single chat message and wait for the answer. Say that a sentence or two each is plenty, and that they can skip any.

1. **What do you do?** Role, field, and what you're working on or curious about now. ("PhD student in computational neuroscience working on spiking models", "engineer at a battery startup", "curious generalist who likes physics".)
2. **What do you want to keep up with?** Topics, problems, methods, as many as they like. Ask them to say which matter most.
3. **What should never show up?** Topics or paper types to skip.
4. **Anyone to watch?** Authors, labs, companies or universities whose papers they always want to see. Optional.

## 3. Draft the topics and confirm

From their answers, draft 3–8 topics. For each:

- **Name**: short and specific ("Battery cathode materials", not "Chemistry").
- **Weight**: `high` for what they said matters most, otherwise `medium`; `low` for side interests.
- **Keywords**: 8–15 terms the pre-filter matches against titles and abstracts (case-insensitive, whole phrases). Include synonyms, acronyms and the phrasings papers actually use ("solid-state electrolyte", "SSE", "lithium metal anode"). Avoid single generic words that match everything ("model", "learning", "system", "data").
- **Notes**: one line on what they care about within the topic (results over theory, real-world use, ...). Claude reads these when ranking.

Pick **arXiv categories**: usually 3–8, the narrowest that cover the topics. The fetch pulls every new paper in these categories, so a broad one (cs.LG gets hundreds a day) means a slower fetch and a bigger list to rank. Common ones:

| Area | Categories |
|---|---|
| AI / ML | cs.LG, cs.AI, cs.CL (language), cs.CV (vision), stat.ML, cs.NE, cs.IR (search/recsys), cs.MA (multi-agent) |
| Robotics / control | cs.RO, eess.SY, cs.SY |
| Systems / hardware / security | cs.AR (architecture), cs.DC (distributed), cs.OS, cs.PF, cs.CR (security), cs.NI (networking), cs.ET (emerging tech) |
| Software / HCI / theory | cs.SE, cs.PL, cs.HC, cs.DS, cs.CC, cs.LO, cs.GT |
| Signals | eess.SP, eess.IV (image/video), eess.AS (audio/speech) |
| Physics | quant-ph, cond-mat.mtrl-sci, cond-mat.mes-hall, cond-mat.supr-con, cond-mat.soft, physics.optics, physics.app-ph, physics.comp-ph, physics.flu-dyn, hep-ph, hep-th, gr-qc, nucl-th |
| Astronomy | astro-ph.CO, astro-ph.EP (exoplanets), astro-ph.GA, astro-ph.HE, astro-ph.SR, astro-ph.IM |
| Biology / medicine | q-bio.NC (neuroscience), q-bio.BM, q-bio.GN, q-bio.QM, q-bio.PE, physics.bio-ph, physics.med-ph |
| Math / stats | math.OC (optimization), math.PR, math.ST, math.NA, stat.ME, stat.AP, stat.CO |
| Economics / finance | econ.EM, econ.GN, econ.TH, q-fin.CP, q-fin.PM, q-fin.ST, q-fin.TR |

Other categories are fine too (arxiv.org/category_taxonomy). Papers are taken from arXiv. Hugging Face Daily Papers (community upvotes) is added automatically when any category is cs.*, eess.* or stat.ML.

Show the draft compactly in chat: each topic as `Name (weight): keyword, keyword, …` plus its note, then the categories, the exclusions and the watchlist. Then ask with AskUserQuestion: "Does this look right?" with the options **Looks good** and **I'll tell you what to change**. Apply changes until they're happy.

## 4. Settings and schedule (one AskUserQuestion, four questions)

1. **What counts as significant to you?** (multiSelect) Options: "Big jumps over the state of the art", "Practical: cheaper, faster, deployable", "Released code, data or weights", "Surprising or negative results". Write each pick as a bullet in plain words, adapted to their field. If they add their own under Other, include it too.
2. **Papers per issue?** "4", "6 (Recommended)", "8", "10".
3. **How deep should summaries go?** "Skim: a quick read", "Medium (Recommended)", "Deep: reads the whole paper, costs more".
4. **Make issues automatically?** "Weekday mornings at 7:00", "Every morning at 7:00", "No, I'll run it myself (Recommended)". They can type another time or days under Other.

## 5. Write and install the profile

Write the profile to `data/tmp/profile.new.md` in exactly the format of `profile.example.md` (read it first), with:

- The settings block: `papers_per_issue` and `depth` from step 4; `lookback_days: 4`, `max_candidates_for_review: 60`, `hf_min_upvotes: 10`, `server_port: 8787`; `arxiv_categories` from step 3 as `[a, b, c]`.
- `# My research profile` and the two short paragraphs about editing and the topic format. Leave out the template's "TEMPLATE:" comment and its placeholder text.
- `## About me`: two or three sentences from their answer to "What do you do?", written so a reader knows what they'd do with a paper (build on it, teach it, invest, just enjoy it). `/daily-paper` uses this for each paper's "why it matters to you".
- `## Interests` with the confirmed topics (`### Name (weight: high)`, a `keywords:` line, a `Notes:` line), `## Exclude` (`keywords: …`; at least something sensible like `survey of surveys` if they gave nothing), `## Watchlist` (`authors: …`, `labs: …` and `venues: …`, any may be empty; `venues` lists journals or conferences, such as Science Robotics or IEEE Transactions on Robotics, whose new papers are pulled in through OpenAlex), `## What "significant" means to me` (bullets), and `## Learned preferences` copied from the example (the comment plus the "(none yet…)" bullet).

Then:

```
python scripts/setup.py install data/tmp/profile.new.md
```

It validates the file and only then saves it as `profile.md`; any previous one is kept in `data/profile-history/`. On errors, fix the draft and run it again. Pass on any warnings that matter (a topic with no keywords, for example).

## 6. Schedule (only if they asked for one)

```
python scripts/schedule.py install --time 07:00 --days weekdays
```

`--days` is `weekdays`, `daily`, or a list like `mon,wed,fri`; `--time` is 24-hour local time. It uses Task Scheduler on Windows, launchd on macOS and a systemd user timer (or cron) on Linux. Relay what it prints: the computer has to be on (or asleep) and they have to be logged in at that time. If it fails, show the error and tell them they can schedule later with the same command. On macOS, if `check` warned about Documents/Desktop/Downloads, repeat that warning here.

## 7. Wrap up

End with a short message:

- The profile is saved. They can change it any time in `profile.md` or on the web page's Profile tab, and Claude learns from their ratings and comments in `## Learned preferences`.
- **Make the first issue:** type `/daily-paper` in this Claude Code session. It takes 10–20 minutes and uses their Claude plan's usage (or API credits). Each issue's usage report shows exactly what it cost.
- **Read, rate and comment in the browser:** `python scripts/serve.py`, then open http://localhost:8787 (use `python3` if that's what worked here). From that page they can also start issues and edit the profile.
- Whether a schedule is set, and how to change it: `python scripts/schedule.py status`, or `remove`.
- Optional: a free Semantic Scholar API key in the `S2_API_KEY` environment variable avoids rate limits on author signals.

Leave `data/tmp/profile.new.md` where it is (Bash here can't delete files, and `/daily-paper` clears `data/tmp/` itself). Don't start `/daily-paper` yourself unless they ask.
