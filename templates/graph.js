// Graph page: featured papers as nodes, lines between similar papers.
// Size = significance, fill = relevance (one neutral ramp), line color = shared research area,
// accent ring = from the latest issue. Data is embedded by render.py (scripts/graph.py).
// The layout is a live force simulation: nodes drift into place, can be dragged (their
// neighbours follow), and the view can be zoomed (wheel, pinch or buttons) and panned (drag the background).
(() => {
  const { el } = DP;
  const capture = (node, id) => { try { node.setPointerCapture(id); } catch { /* pointer already gone */ } };
  const NS = "http://www.w3.org/2000/svg";
  const svgEl = (tag, attrs) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v); return n; };
  const raw = document.getElementById("graph-data");
  const data = raw ? JSON.parse(raw.textContent) : { nodes: [], edges: [], areas: [] };
  const app = document.getElementById("graph-app");
  if (!data.nodes.length) {
    app.replaceChildren(el("div", { class: "card" },
      el("p", { text: data.error ? `The graph couldn't be built: ${data.error}` : "Publish an issue to see the graph." })));
    return;
  }

  // ---- encodings
  const areaInfo = new Map((data.areas || []).map((a) => [a.name, a]));
  const areaColor = (a) => (a && areaInfo.get(a)?.slot) ? `var(--topic-${areaInfo.get(a).slot})` : "var(--g-plain)";
  // Featured papers mostly score 7-9, so the 5 relevance steps are spent where the scores are.
  const REL_STEPS = ["≤4", "5–6", "7", "8", "9–10"];
  const relStep = (r) => r == null ? 0 : r <= 4 ? 1 : r <= 6 ? 2 : r === 7 ? 3 : r === 8 ? 4 : 5;
  // Radius grows with the square of significance: picked papers mostly score 6-9, and this
  // makes each point visible (6 -> 15px, 7 -> 20, 8 -> 24, 9 -> 30, 10 -> 36).
  const sigR = (s) => 4 + 0.32 * s * s;
  const radius = (n) => n.significance == null ? 9 : sigR(n.significance);
  const short = (s, k = 34) => s.length > k ? s.slice(0, k - 1).trimEnd() + "…" : s;
  const nice = (d) => new Date(d + "T12:00:00").toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  const maxW = Math.max(...data.edges.map((e) => e.w), 0.01);
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  data.edges.forEach((e) => { e.s = byId.get(e.a); e.t = byId.get(e.b); });

  // ---- state
  const dates = [...new Set(data.nodes.map((n) => n.date))].sort();
  const fromI = document.getElementById("g-from"), toI = document.getElementById("g-to");
  const cutoff = new Date(new Date(dates.at(-1) + "T12:00:00") - 90 * 864e5).toISOString().slice(0, 10);
  const state = { from: Math.max(0, dates.findIndex((d) => d >= cutoff)), to: dates.length - 1, area: null, pinned: null, sort: ["date", -1] };
  for (const i of [fromI, toI]) { i.min = 0; i.max = dates.length - 1; i.step = 1; i.disabled = dates.length < 2; }
  fromI.value = state.from; toI.value = state.to;
  const visible = () => data.nodes.filter((n) => n.date >= dates[state.from] && n.date <= dates[state.to]);

  // ---- view: world coordinates centred on 0,0; zoom k and pan tx,ty map world -> screen
  const svg = document.getElementById("g-svg");
  const view = { k: 1, tx: 0, ty: 0 };
  let W = 0, H = 0, world, gEdges, gNodes, userMoved = false;
  function size() {
    W = svg.clientWidth || 700; H = Math.max(440, Math.min(Math.round(W * 0.72), Math.round(innerHeight * 0.72)));
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.style.height = H + "px";
    const bg = svg.querySelector(".bg"); if (bg) { bg.setAttribute("width", W); bg.setAttribute("height", H); }
  }
  function applyView() {
    world.setAttribute("transform", `translate(${view.tx.toFixed(1)},${view.ty.toFixed(1)}) scale(${view.k.toFixed(4)})`);
    svg.style.setProperty("--k", view.k);
    svg.classList.toggle("zoomed", view.k >= 1.6);  // zoomed in far enough: every paper gets its label
  }
  const toWorld = (cx, cy) => { const r = svg.getBoundingClientRect(), s = W / r.width; return [((cx - r.left) * s - view.tx) / view.k, ((cy - r.top) * s - view.ty) / view.k]; };
  function zoomAt(factor, sx, sy) {  // sx, sy in viewBox units
    const k = Math.min(5, Math.max(0.25, view.k * factor));
    view.tx = sx - (sx - view.tx) * (k / view.k); view.ty = sy - (sy - view.ty) * (k / view.k); view.k = k;
    userMoved = true; applyView();
  }
  function fit(nodes = visible()) {
    if (!nodes.length) return;
    const pad = 40, xs = nodes.map((n) => n.x), ys = nodes.map((n) => n.y);
    const x0 = Math.min(...xs) - 30, x1 = Math.max(...xs) + 30, y0 = Math.min(...ys) - 30, y1 = Math.max(...ys) + 30;
    const k = Math.min(2, (W - 2 * pad) / Math.max(x1 - x0, 1), (H - 2 * pad) / Math.max(y1 - y0, 1));
    view.k = k; view.tx = W / 2 - k * (x0 + x1) / 2; view.ty = H / 2 - k * (y0 + y1) / 2; applyView();
  }

  // ---- live force simulation (velocity Verlet with decay, after d3-force)
  const hash = (s) => { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return (h >>> 0) / 4294967296; };
  const sim = { alpha: 1, target: 0, nodes: [], edges: [], running: false };
  function tick() {
    const { nodes, edges } = sim, a = sim.alpha;
    for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {  // repulsion
      const p = nodes[i], q = nodes[j];
      let dx = q.x - p.x, dy = q.y - p.y, l2 = dx * dx + dy * dy;
      if (l2 < 1) { dx = hash(p.id + q.id) - 0.5; dy = hash(q.id + p.id) - 0.5; l2 = dx * dx + dy * dy; }
      const f = -900 * a / l2;
      p.vx += dx * f; p.vy += dy * f; q.vx -= dx * f; q.vy -= dy * f;
      const min = radius(p) + radius(q) + 8, l = Math.sqrt(l2);  // collision
      if (l < min) { const m = (min - l) / l * 0.35; p.x -= dx * m; p.y -= dy * m; q.x += dx * m; q.y += dy * m; }
    }
    for (const e of edges) {  // springs: more similar = shorter and stiffer
      const s = e.s, t = e.t, rel = e.w / maxW;
      let dx = t.x + t.vx - s.x - s.vx, dy = t.y + t.vy - s.y - s.vy, l = Math.hypot(dx, dy) || 1;
      const k = (l - (190 - 70 * rel)) / l * a * (0.15 + 0.35 * rel);
      dx *= k; dy *= k; t.vx -= dx / 2; t.vy -= dy / 2; s.vx += dx / 2; s.vy += dy / 2;
    }
    for (const n of nodes) {
      n.vx -= n.x * 0.03 * a; n.vy -= n.y * 0.03 * a;  // gentle pull to the centre keeps loners in view
      if (n.fx != null) { n.x = n.fx; n.y = n.fy; n.vx = n.vy = 0; continue; }
      n.vx *= 0.6; n.vy *= 0.6; n.x += n.vx; n.y += n.vy;
    }
  }
  function run() {
    if (sim.running) return;
    sim.running = true;
    const step = () => {
      sim.alpha += (sim.target - sim.alpha) * 0.02;
      tick(); position();
      if (!userMoved && sim.alpha > 0.05) fit(sim.nodes);  // follow the graph while it first settles
      if (sim.alpha < 0.004 && sim.target === 0) { sim.running = false; return; }
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  function reheat(alpha = 0.6) { sim.alpha = Math.max(sim.alpha, alpha); run(); }

  // ---- drawing
  const tip = document.getElementById("g-tip"), panel = document.getElementById("g-panel");
  let shownEdges = [];
  function draw() {
    size();
    const nodes = visible(), ids = new Set(nodes.map((n) => n.id));
    shownEdges = data.edges.filter((e) => ids.has(e.a) && ids.has(e.b));
    nodes.forEach((n) => {
      if (n.x == null) { const ang = 2 * Math.PI * hash(n.id), r = 60 + 160 * hash(n.id + "r"); n.x = r * Math.cos(ang); n.y = r * Math.sin(ang); }
      n.vx = n.vx || 0; n.vy = n.vy || 0;
    });
    sim.nodes = nodes; sim.edges = shownEdges;
    svg.replaceChildren();
    const bg = svgEl("rect", { class: "bg", x: 0, y: 0, width: W, height: H });
    world = svgEl("g", { class: "world" });
    gEdges = svgEl("g", { class: "edges" }); gNodes = svgEl("g", { class: "nodes" });
    world.append(gEdges, gNodes); svg.append(bg, world);
    for (const e of shownEdges) {
      const g = svgEl("g", { class: "edge" });
      const line = svgEl("line", { class: "vis", stroke: areaColor(e.area), "stroke-width": (1.2 + 2.3 * e.w / maxW).toFixed(2) });
      const hit = svgEl("line", { class: "hit" });
      g.append(line, hit); gEdges.append(g); e.g = g;
      g.addEventListener("pointerenter", (ev) => showTip(ev, edgeTip(e)));
      g.addEventListener("pointermove", moveTip); g.addEventListener("pointerleave", hideTip);
    }
    const labelled = new Set([...nodes].filter((n) => n.significance != null)
      .sort((a, b) => b.significance - a.significance || b.relevance - a.relevance).slice(0, 5).map((n) => n.id));
    for (const n of nodes) {
      const g = svgEl("g", { class: `node${labelled.has(n.id) ? " top" : ""}`, tabindex: "0", role: "button",
        "aria-label": `${n.title}, ${n.shared ? "not scored" : `relevance ${n.relevance}, significance ${n.significance}`}` });
      const r = radius(n);
      if (n.issue === data.latest_issue) g.append(svgEl("circle", { class: "new-ring", r: r + 4 }));
      g.append(svgEl("circle", { class: `dot rel-${relStep(n.relevance)}${n.shared ? " unscored" : ""}`, r }));
      g.append(Object.assign(svgEl("text", { class: "label", x: r + 5, y: 4 }), { textContent: short(n.title) }));
      g.append(Object.assign(svgEl("text", { class: "stars", x: -(r + 4), y: 4, "text-anchor": "end" }), { textContent: n.rating ? `⭐ ${n.rating}` : "" }));
      gNodes.append(g); n.g = g;
      g.addEventListener("pointerenter", (ev) => { if (!dragging) { focus(n); showTip(ev, nodeTip(n)); } });
      g.addEventListener("pointermove", moveTip);
      g.addEventListener("pointerleave", () => { hideTip(); if (!dragging) focus(state.pinned); });
      g.addEventListener("click", () => { if (n.dragged) { n.dragged = false; return; } pin(n); });
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pin(n); } });
      dragNode(g, n);
    }
    applyView(); position(); applyFilter(); focus(state.pinned && nodes.includes(state.pinned) ? state.pinned : null);
    document.getElementById("g-range-label").textContent =
      `${nice(dates[state.from])} – ${nice(dates[state.to])} · ${nodes.length} paper${nodes.length === 1 ? "" : "s"}`;
    renderTable(nodes);
    reheat(0.8);
  }
  function position() {
    for (const e of shownEdges) for (const l of e.g.children) {
      l.setAttribute("x1", e.s.x.toFixed(1)); l.setAttribute("y1", e.s.y.toFixed(1)); l.setAttribute("x2", e.t.x.toFixed(1)); l.setAttribute("y2", e.t.y.toFixed(1));
    }
    for (const n of sim.nodes) n.g?.setAttribute("transform", `translate(${n.x.toFixed(1)},${n.y.toFixed(1)})`);
  }

  // ---- dragging nodes, panning and zooming
  let dragging = null;
  function dragNode(g, n) {
    g.addEventListener("pointerdown", (ev) => {
      ev.stopPropagation(); capture(g, ev.pointerId);
      const [wx, wy] = toWorld(ev.clientX, ev.clientY);
      dragging = { n, ox: n.x - wx, oy: n.y - wy, sx: ev.clientX, sy: ev.clientY, moved: false };
      n.fx = n.x; n.fy = n.y; sim.target = 0.3; reheat(0.3);
    });
    g.addEventListener("pointermove", (ev) => {
      if (dragging?.n !== n) return;
      if (Math.hypot(ev.clientX - dragging.sx, ev.clientY - dragging.sy) > 3) { dragging.moved = true; hideTip(); }
      const [wx, wy] = toWorld(ev.clientX, ev.clientY);
      n.fx = wx + dragging.ox; n.fy = wy + dragging.oy;
    });
    const end = () => { if (dragging?.n !== n) return; n.dragged = dragging.moved; n.fx = n.fy = null; dragging = null; sim.target = 0; };
    g.addEventListener("pointerup", end); g.addEventListener("pointercancel", end);
  }
  const pointers = new Map();
  let pan = null, pinch = null;
  svg.addEventListener("pointerdown", (ev) => {
    pointers.set(ev.pointerId, ev); capture(svg, ev.pointerId);
    if (pointers.size === 2) { const [a, b] = [...pointers.values()]; pinch = { d: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) }; pan = null; }
    else pan = { x: ev.clientX, y: ev.clientY, tx: view.tx, ty: view.ty };
    svg.classList.add("panning");
  });
  svg.addEventListener("pointermove", (ev) => {
    if (!pointers.has(ev.pointerId)) return;
    pointers.set(ev.pointerId, ev);
    const r = svg.getBoundingClientRect(), s = W / r.width;
    if (pinch && pointers.size === 2) {
      const [a, b] = [...pointers.values()], d = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
      zoomAt(d / pinch.d, ((a.clientX + b.clientX) / 2 - r.left) * s, ((a.clientY + b.clientY) / 2 - r.top) * s); pinch.d = d;
    } else if (pan) {
      view.tx = pan.tx + (ev.clientX - pan.x) * s; view.ty = pan.ty + (ev.clientY - pan.y) * s; userMoved = true; applyView();
    }
  });
  const release = (ev) => { pointers.delete(ev.pointerId); if (pointers.size < 2) pinch = null; if (!pointers.size) { pan = null; svg.classList.remove("panning"); } };
  svg.addEventListener("pointerup", release); svg.addEventListener("pointercancel", release);
  svg.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const r = svg.getBoundingClientRect(), s = W / r.width;
    zoomAt(Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0015)), (ev.clientX - r.left) * s, (ev.clientY - r.top) * s);
  }, { passive: false });
  document.querySelectorAll("[data-zoom]").forEach((b) => b.addEventListener("click", () => {
    const z = b.dataset.zoom;
    if (z === "fit") { userMoved = false; fit(); } else zoomAt(z === "in" ? 1.3 : 1 / 1.3, W / 2, H / 2);
  }));

  // ---- focus, filter, pin
  function focus(n) {
    svg.classList.toggle("focusing", !!n);
    const near = new Set(n ? [n.id] : []);
    for (const e of shownEdges) {
      const on = n && (e.s === n || e.t === n);
      e.g.classList.toggle("on", !!on);
      if (on) { near.add(e.a); near.add(e.b); }
    }
    for (const m of sim.nodes) m.g?.classList.toggle("on", near.has(m.id));
  }
  function applyFilter() {
    const a = state.area;
    for (const e of shownEdges) e.g.classList.toggle("faded", a !== null && e.area !== a);
    const keep = new Set(a === null ? [] : shownEdges.filter((e) => e.area === a).flatMap((e) => [e.a, e.b]));
    for (const n of sim.nodes) n.g?.classList.toggle("faded", a !== null && !(a && n.areas.includes(a)) && !keep.has(n.id));
    document.querySelectorAll("#g-topics button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.area === a)));
  }
  function pin(n) {
    state.pinned = state.pinned === n ? null : n;
    focus(state.pinned);
    panel.hidden = !state.pinned;
    if (!state.pinned) { panel.replaceChildren(); return; }
    const neighbours = shownEdges.filter((e) => e.s === n || e.t === n).sort((a, b) => b.w - a.w)
      .map((e) => ({ m: e.s === n ? e.t : e.s, e }));
    panel.replaceChildren(...[
      el("button", { type: "button", class: "gclose", "aria-label": "Close", title: "Close", text: "×", onclick: () => pin(n) }),
      el("h3", { text: n.title }),
      el("div", { class: "gactions" },
        el("a", { class: "btn small primary", href: n.anchor, text: "Go to issue" }),
        n.url ? el("a", { class: "btn small", href: n.url, target: "_blank", rel: "noopener", text: "Open paper" }) : null),
      el("p", { class: "small muted" }, `${nice(n.date)} issue`, n.labs.length ? ` · ${n.labs.join(", ")}` : "",
        n.shared ? ` · shared by ${n.shared_by || "a friend"}` : ""),
      el("p", { class: "gscores" }, n.shared ? el("span", { text: "Not scored (from a friend's issue)" }) :
        [el("span", { text: `Relevance ${n.relevance}/10` }), el("span", { text: `Significance ${n.significance}/10` })],
        n.rating ? el("span", { class: "rated", text: `⭐ ${n.rating}/5 your rating` }) : null),
      el("p", { class: "small", text: n.tldr }),
      n.areas.length ? el("p", { class: "gtopics small" }, n.areas.map((a) => el("span", { class: "gtopic" }, swatch(a), a))) : null,
      neighbours.length ? el("div", { class: "small" }, el("b", { text: "Most similar" }),
        el("ul", { class: "gnear" }, neighbours.map(({ m, e }) => el("li", {},
          el("a", { href: "#", text: short(m.title, 60), onclick: (ev) => { ev.preventDefault(); pin(m); } }),
          el("span", { class: "muted", text: ` · ${e.area || "similar wording"}` })))))
        : el("p", { class: "small muted", text: "No similar papers in this date range." }),
    ].filter(Boolean));
  }

  // ---- tooltip
  const nodeTip = (n) => [el("b", { text: n.title }),
    el("div", { text: `${nice(n.date)} issue${n.issue === data.latest_issue ? " (latest)" : ""}` }),
    el("div", { text: n.shared ? "Not scored (from a friend's issue)" : `Relevance ${n.relevance}/10 · significance ${n.significance}/10` }),
    n.rating ? el("div", { text: `⭐ ${n.rating}/5 your rating` }) : null,
    n.areas[0] ? el("div", { class: "muted", text: n.areas.join(" · ") }) : null];
  const edgeTip = (e) => [el("b", { text: e.area || "Similar wording, no shared area" }),
    el("div", { text: `${short(e.s.title, 40)} ↔ ${short(e.t.title, 40)}` }),
    el("div", { class: "muted", text: `similarity ${e.w.toFixed(2)} (${e.w >= 0.6 * maxW ? "strong" : e.w >= 0.3 * maxW ? "moderate" : "weak"} for this graph)` })];
  function showTip(ev, kids) { tip.replaceChildren(...kids.filter(Boolean)); tip.hidden = false; moveTip(ev); }
  function moveTip(ev) {
    if (tip.hidden) return;
    const pad = 14, r = tip.getBoundingClientRect();
    let x = ev.clientX + pad, y = ev.clientY + pad;
    if (x + r.width > innerWidth - 8) x = ev.clientX - r.width - pad;
    if (y + r.height > innerHeight - 8) y = ev.clientY - r.height - pad;
    tip.style.left = x + "px"; tip.style.top = y + "px";
  }
  function hideTip() { tip.hidden = true; }

  // ---- legends
  const swatch = (a) => el("span", { class: "sw", style: `background:${areaColor(a)}` });
  function legends() {
    const box = document.getElementById("g-topics");
    const items = (data.areas || []).map((a) => a.name);
    if (data.edges.some((e) => !e.area)) items.push("");
    box.replaceChildren(el("span", { class: "l", text: "Line color = shared research area" }), ...items.map((a) => {
      const topics = areaInfo.get(a)?.topics || [];
      return el("button", { type: "button", class: "gchip", "data-area": a, "aria-pressed": "false",
        title: a ? (topics.length ? `Your interests here: ${topics.join("; ")}` : "No profile interest of yours is in this area") : "Similar papers that share no research area",
        onclick: () => { state.area = state.area === a ? null : a; applyFilter(); } }, swatch(a), a || "Similar wording");
    }));
    const ramp = [1, 2, 3, 4, 5].map((i) => el("span", { class: "gkey" }, svgIcon(7, `dot rel-${i}`), REL_STEPS[i - 1]));
    document.getElementById("g-scale").replaceChildren(...[
      el("span", { class: "gkeys" }, el("span", { class: "l", text: "Size" }), el("span", { class: "small", text: "larger = more significant" })),
      el("span", { class: "gkeys" }, el("span", { class: "l", text: "Fill = relevance to you" }), ...ramp),
      el("span", { class: "gkeys" }, svgIcon(7, "dot rel-3", true), el("span", { class: "small", text: "from the latest issue" })),
      data.nodes.some((n) => n.shared) ? el("span", { class: "gkeys" }, svgIcon(7, "dot rel-0 unscored"), el("span", { class: "small", text: "not scored (friend's issue)" })) : null,
      el("span", { class: "gkeys gstar-key", "data-star-key": "", hidden: !data.nodes.some((n) => n.rating) }, el("span", { text: "⭐ 4" }), el("span", { class: "small", text: "your rating (1–5)" })),
    ].filter(Boolean));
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
    const val = (n) => key === "area" ? (n.areas[0] || "") : key === "title" ? n.title.toLowerCase() : (n[key] ?? -1);
    const rows = [...nodes].sort((a, b) => (val(a) > val(b) ? 1 : val(a) < val(b) ? -1 : 0) * dir);
    document.querySelector("#g-table tbody").replaceChildren(...rows.map((n) => el("tr", {},
      el("td", {}, el("a", { href: n.anchor, text: n.title })),
      el("td", { text: nice(n.date) }),
      el("td", { class: "n", text: n.relevance ?? "–" }), el("td", { class: "n", text: n.significance ?? "–" }),
      el("td", {}, n.areas[0] ? [swatch(n.areas[0]), " ", n.areas[0]] : el("span", { class: "muted", text: "–" })))));
    document.querySelectorAll("#g-table th").forEach((th) => th.setAttribute("aria-sort",
      th.dataset.sort === key ? (dir > 0 ? "ascending" : "descending") : "none"));
  }
  document.querySelectorAll("#g-table th").forEach((th) => th.addEventListener("click", () => {
    state.sort = [th.dataset.sort, state.sort[0] === th.dataset.sort ? -state.sort[1] : (th.dataset.sort === "title" || th.dataset.sort === "area" ? 1 : -1)];
    renderTable(visible());
  }));
  document.querySelectorAll("[data-view]").forEach((b) => b.addEventListener("click", () => {
    const table = b.dataset.view === "table";
    document.getElementById("g-table-view").hidden = !table;
    document.getElementById("g-graph-view").hidden = table;
    document.querySelectorAll("[data-view]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    if (!table) draw();
  }));

  // ---- controls
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && state.pinned) pin(state.pinned); });
  const onRange = (which) => {
    let f = +fromI.value, t = +toI.value;
    if (f > t) { if (which === "from") t = f; else f = t; fromI.value = f; toI.value = t; }
    state.from = f; state.to = t; userMoved = false; draw();
  };
  fromI.addEventListener("input", () => onRange("from"));
  toI.addEventListener("input", () => onRange("to"));
  let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { size(); if (!userMoved) fit(); }, 200); });

  // Ratings change between renders: with the server running, fetch the current ones.
  async function refreshRatings() {
    if (DP.offline) return;
    let r;
    try { r = (await DP.api("/api/ratings")).ratings || {}; } catch { return; }
    for (const n of data.nodes) {
      n.rating = r[n.id] ?? null;
      const t = n.g?.querySelector(".stars");
      if (t) t.textContent = n.rating ? `⭐ ${n.rating}` : "";
    }
    const key = document.querySelector("[data-star-key]");
    if (key) key.hidden = !data.nodes.some((n) => n.rating);
    if (state.pinned) { const p = state.pinned; state.pinned = null; pin(p); }
  }

  legends();
  draw();
  refreshRatings();
  addEventListener("focus", refreshRatings);
})();
