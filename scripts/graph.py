"""Build the data for the Graph page: every paper featured in a published issue, linked to
the papers most similar to it.

Usage: python scripts/graph.py     print the graph as JSON (render.py embeds it in site/graph.html)

Nodes carry Claude's relevance and significance scores, the issue they appeared in and
their profile topics. Edges join each paper to its K nearest papers by TF-IDF cosine
similarity of its title, tags, TL;DR, summary and abstract, above a floor.

Edges are colored by broad research AREA, not by profile topic: profiles differ in how many
topics they have and how narrow they are, so each topic is sorted into one of a few fixed
areas (AREAS) by the words in its name and keywords. An edge's area is the one both papers
share that carries the most profile weight ("" if they share none).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections import Counter

from common import CANDIDATES, PAPERS, keyword_pattern, load_profile, published_issues, read_json, utf8_stdout

K = 3          # nearest neighbours kept per paper
FLOOR = 0.05   # minimum cosine similarity for the 2nd and 3rd neighbours
NEAREST = 0.02 # the single nearest neighbour is kept down to this, so few papers end up alone
TOPIC_BOOST = 3  # a shared profile topic counts like this many shared words
WEIGHTS = {"high": 3, "medium": 2, "low": 1}
# Broad areas, in a fixed order so an area keeps its color for every profile. A topic goes to
# the area whose words match its name (x3) and keywords best; no match at all -> "Other".
AREAS = [
    ("Language models & reasoning",
     "language model, LLM, NLP, natural language, text, reasoning, chain-of-thought, reinforcement learning, RL, "
     "RLHF, RLVR, post-training, fine-tuning, instruction tuning, pretraining, scaling law, scaling, foundation model, "
     "frontier model, transformer, attention, mixture of experts, MoE, long context, tokenizer, translation, "
     "question answering, retrieval, RAG, test-time compute, math, code generation, program synthesis, coding"),
    ("Agents & robotics",
     "agent, agentic, tool use, computer use, web agent, planning, multi-agent, robot, robotics, embodied, "
     "manipulation, locomotion, navigation, humanoid, dexterous, autonomous, self-driving, autonomous driving, drone, "
     "control, sim-to-real, VLA, vision-language-action, teleoperation, world model, imitation learning, policy"),
    ("Vision, audio & multimodal",
     "vision, computer vision, image, video, visual, multimodal, vision-language, 3D, point cloud, diffusion, "
     "generative, image generation, video generation, speech, ASR, audio, music, segmentation, detection, rendering, "
     "NeRF, gaussian splatting, OCR"),
    ("Systems & hardware",
     "efficient, efficiency, efficient inference, inference serving, LLM inference, serving, throughput, latency, quantization, distillation, pruning, sparsity, "
     "kernel, GPU, TPU, accelerator, hardware, ASIC, FPGA, chip, chiplet, memory, HBM, compiler, distributed, "
     "systems, datacenter, on-device, edge, neuromorphic, photonic, analog computing, quantum, qubit, "
     "error correction, energy"),
    ("Methods, theory & safety",
     "safety, AI safety, alignment, interpretability, mechanistic interpretability, explainability, jailbreak, "
     "red teaming, robustness, adversarial, fairness, bias, privacy, security, oversight, deception, reward hacking, "
     "theory, theoretical, learning theory, generalization, optimization, causal, causality, bayesian, probabilistic, "
     "statistical, graph neural network, GNN, benchmark, evaluation, uncertainty, calibration"),
    ("Science & applications",
     "biology, protein, genomics, single-cell, chemistry, molecule, drug, materials, physics, climate, weather, "
     "earth, medical, medicine, clinical, health, healthcare, neuroscience, brain, finance, economics, education, "
     "law, social science, recommender, scientific discovery"),
]
AREA_WORDS = [(name, [keyword_pattern(w.strip()) for w in words.split(",") if w.strip()]) for name, words in AREAS]
TOKEN = re.compile(r"[a-z][a-z0-9\-]+")
STOP = set("""a about above across after again against all also among an and any are as at be because been
before being below between both but by can could did do does doing down during each few for from further had
has have having here how however i if in into is it its itself just more most much new no nor not now of off
on once only or other our out over own per same should so some such than that the their them then there these
they this those through to too under until up upon us use used uses using very via was we were what when where
which while who whom why will with within without would yet you your paper papers propose proposed proposes
show shows shown method methods approach approaches results result work based model models task tasks
existing prior first two three one achieve achieves well large often across further make makes""".split())


def tokens(text: str) -> list[str]:
    return [t.strip("-") for t in TOKEN.findall(text.lower()) if t.strip("-") not in STOP and len(t) > 2]


def paper_text(p: dict, abstract: str) -> str:
    tags = " ".join(p.get("tags") or [])
    return " ".join([p.get("title", "")] * 2 + [tags] * 2 +
                    [p.get("tldr", ""), p.get("summary", ""), abstract])


def tfidf(docs: list[list[str]]) -> list[dict[str, float]]:
    n = len(docs)
    df = Counter(t for d in docs for t in set(d))
    vecs = []
    for d in docs:
        tf = Counter(d)
        v = {t: (1 + math.log(c)) * math.log((1 + n) / (1 + df[t])) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        vecs.append({t: x / norm for t, x in v.items() if x > 0})
    return vecs


def cosine(a: dict, b: dict) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(t, 0.0) for t, x in a.items())


def abstracts_for(date: str) -> dict[str, str]:
    return {c["id"]: c.get("abstract", "") for c in read_json(CANDIDATES / f"{date}.json", {}).get("candidates", [])}


def match_topics(text: str, topics: list[dict]) -> list[str]:
    """Profile topics with at least two keyword hits in the text (for papers with no recorded
    topics, such as those from a friend's guide). One hit in a long summary is too often noise."""
    return [t["name"] for t in topics
            if sum(1 for k in t.get("keywords", []) if keyword_pattern(k).search(text)) >= 2]


def area_of(topic: dict) -> str:
    """The broad area a profile topic belongs to ("" if none fits)."""
    name, kws = topic["name"], " | ".join(topic.get("keywords", []))
    best, best_score = "", 0
    for area, pats in AREA_WORDS:
        score = sum(3 * bool(p.search(name)) + bool(p.search(kws)) for p in pats)
        if score > best_score:
            best, best_score = area, score
    return best


def text_areas(text: str) -> list[str]:
    """Areas for a paper with no profile topics: at least three distinct area words."""
    return [a for a, pats in AREA_WORDS if sum(1 for p in pats if p.search(text)) >= 3]


def build(render=None) -> dict:
    """render: the render module (passed in when render.py itself is running)."""
    if render is None:
        import render
    try:
        topics = load_profile()["topics"]
    except (OSError, KeyError):
        topics = []
    rank = {t["name"]: (WEIGHTS.get(t.get("weight"), 2), -i) for i, t in enumerate(topics)}
    topic_area = {t["name"]: area_of(t) or "Other" for t in topics}
    area_weight = Counter()  # how much of the profile sits in each area: decides which shared area an edge shows
    for t in topics:
        area_weight[topic_area[t["name"]]] += WEIGHTS.get(t.get("weight"), 2)
    order = [a for a, _ in AREAS] + ["Other"]
    area_rank = lambda a: (area_weight[a], -order.index(a))
    import feedback
    ratings = feedback.paper_ratings()
    nodes, texts, seen = [], [], set()
    keys = published_issues()
    for key in keys:
        try:
            issue, _ = render.load_issue(key)
        except render.RenderError:
            continue
        abstracts = abstracts_for(issue["date"])
        shared = bool(issue.get("imported_at"))
        for n, p in enumerate(issue["papers"], 1):
            if p["id"] in seen:  # first appearance wins
                continue
            seen.add(p["id"])
            abstract = abstracts.get(p["id"]) or read_json(PAPERS / p["id"] / "paper.json", {}).get("abstract", "")
            text = paper_text(p, abstract)
            mine = [t for t in (p.get("topics") or []) if t in rank] or match_topics(text, topics)
            sc = p.get("scores") or {}
            areas = list(dict.fromkeys(topic_area[t] for t in mine)) or text_areas(text)
            nodes.append({
                "id": p["id"], "title": p.get("title") or p["id"], "date": issue["date"],
                "published": p.get("published", ""), "issue": key, "anchor": f"{key}.html#p{n}",
                "url": render.paper_link(p), "relevance": None if shared else sc.get("relevance"),
                "significance": None if shared else sc.get("significance"),
                "topics": sorted(mine, key=lambda t: rank[t], reverse=True),
                "areas": sorted(areas, key=area_rank, reverse=True),
                "labs": [l["name"] for l in p.get("labs") or []], "tldr": p.get("tldr", ""),
                "tags": p.get("tags") or [], "shared": shared,
                "shared_by": issue.get("shared_by", "") if shared else "", "rating": ratings.get(p["id"])})
            texts.append(tokens(text) + [f"topic#{t}" for t in mine for _ in range(TOPIC_BOOST)])
    vecs = tfidf(texts)
    pairs = {}
    for i in range(len(nodes)):
        sims = sorted(((cosine(vecs[i], vecs[j]), j) for j in range(len(nodes)) if j != i), reverse=True)
        for rank_j, (s, j) in enumerate(sims[:K]):
            if s >= (NEAREST if rank_j == 0 else FLOOR):
                pairs[(min(i, j), max(i, j))] = s
    edges = []
    for (i, j), s in sorted(pairs.items()):
        common = set(nodes[i]["areas"]) & set(nodes[j]["areas"])
        area = max(common, key=area_rank) if common else ""
        edges.append({"a": nodes[i]["id"], "b": nodes[j]["id"], "w": round(s, 3), "area": area})
    return {"generated": dt.datetime.now().isoformat(timespec="seconds"),
            "latest_issue": keys[-1] if keys else "",
            "areas": [{"name": a, "slot": order.index(a) + 1 if a != "Other" else 0,
                       "topics": [t["name"] for t in topics if topic_area[t["name"]] == a]}
                      for a in order if any(a in n["areas"] for n in nodes) or any(e["area"] == a for e in edges)],
            "nodes": nodes, "edges": edges}


if __name__ == "__main__":
    utf8_stdout()
    print(json.dumps(build(), indent=1, ensure_ascii=False))
