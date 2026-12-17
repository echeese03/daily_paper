---
# ---- Issue settings (override per run: /daily-paper --papers 8 --depth deep) ----
papers_per_issue: 6            # 5-8 recommended
depth: medium                  # skim | medium | deep
lookback_days: 4               # submission window (arXiv announces 1-3 days late); widens if you skip days
max_candidates_for_review: 60  # how many pre-filtered papers Claude reads abstracts for
hf_min_upvotes: 10             # Hugging Face papers above this always make the candidate pool
arxiv_categories: [cs.LG]      # the arXiv categories to pull from: https://arxiv.org/category_taxonomy
server_port: 8787
---

# My research profile

<!-- TEMPLATE: run /daily-paper-setup in Claude Code to fill this in by answering a few
     questions, or replace every placeholder below yourself and delete this comment.
     /daily-paper won't run while this comment is here. -->

Edit anything above "Learned preferences". Claude reads the whole file when ranking,
so free-text notes under a topic are used too, not just the keywords.

Format for topics: `### Name (weight: high|medium|low)` then a `keywords:` line
(comma-separated, matched case-insensitively against titles and abstracts).

## About me
A sentence or two on what you do and what you'd do with a paper (build on it, teach it,
invest in it, or just enjoy it). Claude uses this for "why it matters to you".

## Interests

### Your most important topic (weight: high)
keywords: a specific phrase papers use, a synonym, an acronym, a related method
Notes: what you care about within this topic.

### A second topic (weight: medium)
keywords: another phrase, another synonym
Notes: what you care about within this topic.

### A side interest (weight: low)
keywords: one more phrase
Notes: only the biggest results here.

## Exclude
keywords: survey of surveys

## Watchlist
authors:
labs:
venues:

## What "significant" means to me
- A real jump over the state of the art, not a marginal benchmark gain.
- Results that change what is practical: cost, speed, scale, deployability.
- Surprising or negative results that overturn common assumptions.
- Released code, data, or models that others can build on.

## Learned preferences
<!-- Maintained by Claude from your ratings and comments. Claude edits ONLY this section.
     Feel free to delete lines you disagree with. -->
- (none yet: rate papers and leave comments in the daily issue to teach me)
