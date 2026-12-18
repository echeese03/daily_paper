// Graph page: featured papers as nodes, lines between similar papers.
// Size = significance, fill = relevance (one neutral ramp), line colour = shared profile topic,
// accent ring = from the latest issue. Data is embedded by render.py (scripts/graph.py).
(() => {
  const { el } = DP;
  const NS = "http://www.w3.org/2000/svg";
  const svgEl = (tag, attrs) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v); return n; };
  const raw = document.getElementById("graph-data");
  const data = raw ? JSON.parse(raw.textContent) : { nodes: [], edges: [], topics: [] };
  const app = document.getElementById("graph-app");
  if (!data.nodes.length) {
    app.replaceChildren(el("div", { class: "card" },
      el("p", { text: data.error ? `The graph couldn't be built: ${data.error}` : "Publish an issue to see the graph." })));
    return;
  }

  // ---- encodings
  const SLOTS = 8;  // categorical slots defined in style.css (--topic-1 … --topic-8)
  const topicSlot = new Map(data.topics.map((t, i) => [t.name, i < SLOTS ? i + 1 : 0]));
  const topicColor = (t) => (t && topicSlot.get(t)) ? `var(--topic-${topicSlot.get(t)})` : "var(--g-plain)";
  // Featured papers mostly score 7-9, so the 5 steps are spent where the scores are.
  const REL_STEPS = ["≤4", "5–6", "7", "8", "9–10"];
  const relStep = (r) => r == null ? 0 : r <= 4 ? 1 : r <= 6 ? 2 : r === 7 ? 3 : r === 8 ? 4 : 5;
  const radius = (n) => n.significance == null ? 8 : 3 + 3.2 * Math.sqrt(n.significance);  // area ~ significance
  const short = (s, k = 34) => s.length > k ? s.slice(0, k - 1).trimEnd() + "…" : s;
  const nice = (d) => new Date(d + "T12:00:00").toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  const maxW = Math.max(...data.edges.map((e) => e.w), 0.01);
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  data.edges.forEach((e) => { e.s = byId.get(e.a); e.t = byId.get(e.b); });
  const edgeTopicsUsed = new Set(data.edges.map((e) => e.topic));

  // ---- state
  const dates = [...new Set(data.nodes.map((n) => n.date))].sort();
  const fromI = document.getElementById("g-from"), toI = document.getElementById("g-to");
  const cutoff = new Date(new Date(dates.at(-1) + "T12:00:00") - 90 * 864e5).toISOString().slice(0, 10);
  let state = { from: Math.max(0, dates.findIndex((d) => d >= cutoff)), to: dates.length - 1, topic: null, pinned: null, sort: ["date", -1] };
  for (const i of [fromI, toI]) { i.min = 0; i.max = dates.length - 1; i.step = 1; i.disabled = dates.length < 2; }
  fromI.value = state.from; toI.value = state.to;

  const visible = () => data.nodes.filter((n) => n.date >= dates[state.from] && n.date <= dates[state.to]);

  // ---- deterministic layout (seeded by paper ids)
  const hash = (s) => { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return (h >>> 0) / 4294967296; };
  const svg = document.getElementById("g-svg");
  let W = 0, H = 0;
  function layout(nodes) {
    W = svg.clientWidth || 700; H = Math.max(420, Math.min(640, Math.round(W * 0.7)));
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.style.height = H + "px";
    const ids = new Set(nodes.map((n) => n.id));
    const edges = data.edges.filter((e) => ids.has(e.a) && ids.has(e.b));
    nodes.forEach((n) => { if (n.x == null) { n.x = W * (0.2 + 0.6 * hash(n.id)); n.y = H * (0.2 + 0.6 * hash(n.id + "y")); } });
    const area = W * H, k = Math.min(150, Math.sqrt(area / Math.max(nodes.length, 1)) * 0.45);
    for (let it = 0, temp = W / 8; it < 320; it++, temp *= 0.985) {
      for (const n of nodes) { n.dx = 0; n.dy = 0; }
      for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i], b = nodes[j];
        let dx = a.x - b.x, dy = a.y - b.y, d = Math.hypot(dx, dy) || 0.01;
        const f = (k * k) / d + (d < radius(a) + radius(b) + 14 ? 40 : 0);  // repulsion + collision
        a.dx += dx / d * f; a.dy += dy / d * f; b.dx -= dx / d * f; b.dy -= dy / d * f;
      }
      for (const e of edges) {
        const a = e.s, b = e.t, dx = a.x - b.x, dy = a.y - b.y, d = Math.hypot(dx, dy) || 0.01;
        const f = (d * d) / k * (0.5 + e.w / maxW);  // stronger similarity pulls closer
        a.dx -= dx / d * f; a.dy -= dy / d * f; b.dx += dx / d * f; b.dy += dy / d * f;
      }
      for (const n of nodes) {
        n.dx += (W / 2 - n.x) * 0.6; n.dy += (H / 2 - n.y) * 0.6;  // gravity keeps loners near the middle
        const d = Math.hypot(n.dx, n.dy) || 1, step = Math.min(d, temp);
        n.x = Math.min(W - 24, Math.max(24, n.x + n.dx / d * step));
        n.y = Math.min(H - 24, Math.max(24, n.y + n.dy / d * step));
      }
    }
    return edges;
  }

  // ---- drawing
  const tip = document.getElementById("g-tip"), panel = document.getElementById("g-panel");
  let shownEdges = [], gEdges, gNodes;
  function draw() {
    const nodes = visible();
    shownEdges = layout(nodes);
    svg.replaceChildren();
    gEdges = svgEl("g", { class: "edges" }); gNodes = svgEl("g", { class: "nodes" });
    svg.append(gEdges, gNodes);
    for (const e of shownEdges) {
      const g = svgEl("g", { class: "edge" });
      const line = svgEl("line", { stroke: topicColor(e.topic), "stroke-width": (1 + 2 * e.w / maxW).toFixed(2) });
      const hit = svgEl("line", { class: "hit" });
      g.append(line, hit); gEdges.append(g); e.g = g;
      g.addEventListener("pointerenter", (ev) => showTip(ev, edgeTip(e)));
      g.addEventListener("pointermove", moveTip); g.addEventListener("pointerleave", hideTip);
    }
    const labelled = new Set([...nodes].filter((n) => n.significance != null)
      .sort((a, b) => b.significance - a.significance || b.relevance - a.relevance).slice(0, 5).map((n) => n.id));
    for (const n of nodes) {
      const g = svgEl("g", { class: "node", tabindex: "0", role: "button", "aria-label": `${n.title}, ${n.shared ? "not scored" : `relevance ${n.relevance}, significance ${n.significance}`}` });
      const r = radius(n);
      if (n.issue === data.latest_issue) g.append(svgEl("circle", { class: "new-ring", r: r + 4 }));
      g.append(svgEl("circle", { class: `dot rel-${relStep(n.relevance)}${n.shared ? " unscored" : ""}`, r }));
      if (labelled.has(n.id)) g.append(Object.assign(svgEl("text", { class: "label", x: r + 5, y: 4 }), { textContent: short(n.title) }));
      gNodes.append(g); n.g = g;
      g.addEventListener("pointerenter", (ev) => { focus(n); showTip(ev, nodeTip(n)); });
      g.addEventListener("pointermove", moveTip);
      g.addEventListener("pointerleave", () => { hideTip(); focus(state.pinned); });
      g.addEventListener("click", () => { if (n.dragged) { n.dragged = false; return; } pin(n); });
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pin(n); } });
      drag(g, n);
    }
    position(); applyFilter(); focus(state.pinned && nodes.includes(state.pinned) ? state.pinned : null);
    document.getElementById("g-range-label").textContent =
      `${nice(dates[state.from])} – ${nice(dates[state.to])} · ${nodes.length} paper${nodes.length === 1 ? "" : "s"}`;
    renderTable(nodes);
  }
  function position() {
    for (const e of shownEdges) for (const l of e.g.children) {
      l.setAttribute("x1", e.s.x); l.setAttribute("y1", e.s.y); l.setAttribute("x2", e.t.x); l.setAttribute("y2", e.t.y);
    }
    for (const n of visible()) {
      if (!n.g) continue;
      n.g.setAttribute("transform", `translate(${n.x.toFixed(1)},${n.y.toFixed(1)})`);
      const label = n.g.querySelector("text");  // labels on the right half sit left of the dot
      if (label) { const left = n.x > W * 0.6, r = radius(n) + 5; label.setAttribute("x", left ? -r : r); label.setAttribute("text-anchor", left ? "end" : "start"); }
    }
  }
  function drag(g, n) {
    let start = null;
    g.addEventListener("pointerdown", (ev) => { start = { x: ev.clientX, y: ev.clientY, nx: n.x, ny: n.y, moved: false }; g.setPointerCapture(ev.pointerId); });
    g.addEventListener("pointermove", (ev) => {
      if (!start) return;
      const s = W / svg.getBoundingClientRect().width;
      const dx = (ev.clientX - start.x) * s, dy = (ev.clientY - start.y) * s;
      if (Math.hypot(dx, dy) > 3) start.moved = true;
      n.x = Math.min(W - 12, Math.max(12, start.nx + dx)); n.y = Math.min(H - 12, Math.max(12, start.ny + dy));
      position();
    });
    g.addEventListener("pointerup", () => { n.dragged = !!start?.moved; start = null; });
  }

  // ---- focus, filter, pin
  function focus(n) {
    svg.classList.toggle("focusing", !!n);
    const near = new Set(n ? [n.id] : []);
    for (const e of shownEdges) {
      const on = n && (e.s === n || e.t === n);
      e.g.classList.toggle("on", !!on);
      if (on) { near.add(e.a); near.add(e.b); }
    }
    for (const m of visible()) m.g?.classList.toggle("on", near.has(m.id));
  }
  function applyFilter() {
    const t = state.topic;
    for (const e of shownEdges) e.g.classList.toggle("faded", t !== null && e.topic !== t);
    const keep = new Set(t === null ? [] : shownEdges.filter((e) => e.topic === t).flatMap((e) => [e.a, e.b]));
    for (const n of visible()) n.g?.classList.toggle("faded", t !== null && !(t && n.topics.includes(t)) && !keep.has(n.id));
    document.querySelectorAll("#g-topics button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.topic === t)));
  }
  function pin(n) {
    state.pinned = state.pinned === n ? null : n;
    focus(state.pinned);
    if (!state.pinned) { panel.replaceChildren(el("p", { class: "muted small", text: "Hover a paper for details, click it to pin them here." })); return; }
    const neighbours = shownEdges.filter((e) => e.s === n || e.t === n).sort((a, b) => b.w - a.w)
      .map((e) => ({ m: e.s === n ? e.t : e.s, e }));
    panel.replaceChildren(
      el("h3", {}, n.url ? el("a", { href: n.url, target: "_blank", rel: "noopener", text: n.title }) : n.title),
      el("p", { class: "small muted" }, `${nice(n.date)} issue`, n.labs.length ? ` · ${n.labs.join(", ")}` : "",
        n.shared ? ` · shared by ${n.shared_by || "a friend"}` : ""),
      el("p", { class: "gscores" }, n.shared ? el("span", { text: "Not scored (from a friend's issue)" }) :
        [el("span", { text: `Relevance ${n.relevance}/10` }), el("span", { text: `Significance ${n.significance}/10` })]),
      el("p", { class: "small", text: n.tldr }),
      n.topics.length ? el("p", { class: "gtopics small" }, n.topics.map((t) => el("span", { class: "gtopic" }, swatch(t), t))) : null,
      neighbours.length ? el("div", { class: "small" }, el("b", { text: "Most similar" }),
        el("ul", { class: "gnear" }, neighbours.map(({ m, e }) => el("li", {},
          el("a", { href: "#", text: short(m.title, 60), onclick: (ev) => { ev.preventDefault(); pin(m); } }),
          el("span", { class: "muted", text: ` · ${e.topic || "similar wording"}` }))))) : el("p", { class: "small muted", text: "No similar papers in this date range." }),
      el("p", { class: "small" }, el("a", { href: n.anchor, text: "Read it in the issue →" })));
  }

  // ---- tooltip
  const nodeTip = (n) => [el("b", { text: n.title }),
    el("div", { text: `${nice(n.date)} issue${n.issue === data.latest_issue ? " (latest)" : ""}` }),
    el("div", { text: n.shared ? "Not scored (from a friend's issue)" : `Relevance ${n.relevance}/10 · significance ${n.significance}/10` }),
    n.topics[0] ? el("div", { class: "muted", text: n.topics[0] }) : null];
  const edgeTip = (e) => [el("b", { text: e.topic || "Similar wording, no shared interest" }),
    el("div", { text: `${short(e.s.title, 40)} ↔ ${short(e.t.title, 40)}` }),
    el("div", { class: "muted", text: `similarity ${e.w.toFixed(2)} (${e.w >= 0.6 * maxW ? "strong" : e.w >= 0.3 * maxW ? "moderate" : "weak"} for this graph)` })];
  function showTip(ev, kids) { tip.replaceChildren(...kids.filter(Boolean)); tip.hidden = false; moveTip(ev); }
  function moveTip(ev) {
    const pad = 14, r = tip.getBoundingClientRect();
    let x = ev.clientX + pad, y = ev.clientY + pad;
    if (x + r.width > innerWidth - 8) x = ev.clientX - r.width - pad;
    if (y + r.height > innerHeight - 8) y = ev.clientY - r.height - pad;
    tip.style.left = x + "px"; tip.style.top = y + "px";
  }
  function hideTip() { tip.hidden = true; }

  // ---- legends
  const swatch = (t) => el("span", { class: "sw", style: `background:${topicColor(t)}` });
  function legends() {
    const box = document.getElementById("g-topics");
    const items = data.topics.filter((t) => edgeTopicsUsed.has(t.name) || data.nodes.some((n) => n.topics.includes(t.name)))
      .map((t) => t.name);
    if (edgeTopicsUsed.has("")) items.push("");
    box.replaceChildren(el("span", { class: "l", text: "Line colour = shared interest" }), ...items.map((t) =>
      el("button", { type: "button", class: "gchip", "data-topic": t, "aria-pressed": "false",
        onclick: () => { state.topic = state.topic === t ? null : t; applyFilter(); } },
        swatch(t), t || "Similar wording")));
    const sizes = [2, 5, 10].map((s) => { const r = 3 + 3.2 * Math.sqrt(s); return el("span", { class: "gkey" },
      svgIcon(r, "dot rel-3"), `${s}`); });
    const ramp = [1, 2, 3, 4, 5].map((i) => el("span", { class: "gkey" }, svgIcon(7, `dot rel-${i}`), REL_STEPS[i - 1]));
    document.getElementById("g-scale").replaceChildren(
      el("span", { class: "gkeys" }, el("span", { class: "l", text: "Size = significance" }), ...sizes),
      el("span", { class: "gkeys" }, el("span", { class: "l", text: "Fill = relevance to you" }), ...ramp),
      el("span", { class: "gkeys" }, svgIcon(7, "dot rel-3", true), el("span", { class: "small", text: "from the latest issue" })),
      data.nodes.some((n) => n.shared) ? el("span", { class: "gkeys" }, svgIcon(7, "dot rel-0 unscored"), el("span", { class: "small", text: "not scored (friend's issue)" })) : null);
  }
  function svgIcon(r, cls, ring) {
    const s = Math.ceil(r + (ring ? 6 : 2)) * 2, svgI = svgEl("svg", { width: s, height: s, viewBox: `${-s / 2} ${-s / 2} ${s} ${s}`, class: "gicon", "aria-hidden": "true" });
    if (ring) svgI.append(svgEl("circle", { class: "new-ring", r: r + 4 }));
    svgI.append(svgEl("circle", { class: cls, r }));
    return svgI;
  }

  // ---- table view
  function renderTable(nodes) {
    const [key, dir] = state.sort;
    const val = (n) => key === "topic" ? (n.topics[0] || "") : key === "title" ? n.title.toLowerCase() : (n[key] ?? -1);
    const rows = [...nodes].sort((a, b) => (val(a) > val(b) ? 1 : val(a) < val(b) ? -1 : 0) * dir);
    document.querySelector("#g-table tbody").replaceChildren(...rows.map((n) => el("tr", {},
      el("td", {}, el("a", { href: n.anchor, text: n.title })),
      el("td", { text: nice(n.date) }),
      el("td", { class: "n", text: n.relevance ?? "–" }), el("td", { class: "n", text: n.significance ?? "–" }),
      el("td", {}, n.topics[0] ? [swatch(n.topics[0]), " ", n.topics[0]] : el("span", { class: "muted", text: "–" })))));
    document.querySelectorAll("#g-table th").forEach((th) => th.setAttribute("aria-sort",
      th.dataset.sort === key ? (dir > 0 ? "ascending" : "descending") : "none"));
  }
  document.querySelectorAll("#g-table th").forEach((th) => th.addEventListener("click", () => {
    state.sort = [th.dataset.sort, state.sort[0] === th.dataset.sort ? -state.sort[1] : (th.dataset.sort === "title" || th.dataset.sort === "topic" ? 1 : -1)];
    renderTable(visible());
  }));
  document.querySelectorAll("[data-view]").forEach((b) => b.addEventListener("click", () => {
    const table = b.dataset.view === "table";
    document.getElementById("g-table-view").hidden = !table;
    document.getElementById("g-graph-view").hidden = table;
    document.getElementById("g-scale").hidden = table;
    document.querySelectorAll("[data-view]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    if (!table) draw();
  }));

  // ---- controls
  const onRange = (which) => {
    let f = +fromI.value, t = +toI.value;
    if (f > t) { if (which === "from") t = f; else f = t; fromI.value = f; toI.value = t; }
    state.from = f; state.to = t; draw();
  };
  fromI.addEventListener("input", () => onRange("from"));
  toI.addEventListener("input", () => onRange("to"));
  let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { data.nodes.forEach((n) => { n.x = n.y = null; }); draw(); }, 200); });

  legends();
  draw();
})();
