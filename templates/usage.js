// Usage: list of run reports + a detail view (KPIs, ranked bars, tables).
(() => {
  const { el, api, usd, tok, dur, when, modelName } = DP;
  const app = document.getElementById("app");
  if (DP.offline) return DP.needServer(app);
  const $ = (id) => document.getElementById(id);
  const tip = el("div", { class: "tip", hidden: true });
  document.body.append(tip);
  let reports = [];

  const label = (m) => m === "full" ? "Daily issue" : m === "respond" ? "Feedback replies" : m;
  const models = (o) => Object.keys(o || {}).map(modelName).join(", ") || "–";
  const pct = (x) => `${Math.round((x || 0) * 100)}%`;

  async function init() {
    try { reports = (await api("/api/usage")).reports; } catch { return DP.needServer(app); }
    const tb = $("list").querySelector("tbody");
    if (!reports.length) tb.append(el("tr", {}, el("td", { colspan: 8, class: "muted" }, "No usage reports yet. Each run writes one when it finishes.")));
    for (const r of reports) {
      tb.append(el("tr", { class: "click", "data-file": r.file, onclick: () => { location.hash = r.file; } },
        el("td", {}, when(r.started)), el("td", {}, label(r.mode) + (r.status && r.status !== "done" ? ` (${r.status})` : "")),
        el("td", {}, r.source), el("td", {}, models(r.models) + (r.effort ? ` · ${r.effort}` : "")),
        el("td", { class: "n" }, r.papers || "–"), el("td", { class: "n" }, r.calls),
        el("td", { class: "n" }, dur(r.duration_s)), el("td", { class: "n" }, usd(r.cost))));
    }
    window.addEventListener("hashchange", route);
    route();
  }

  function route() {
    const f = decodeURIComponent(location.hash.slice(1)) || (reports[0] && reports[0].file);
    document.querySelectorAll("#list tr[data-file]").forEach((tr) => tr.classList.toggle("sel", tr.dataset.file === f));
    if (f) show(f);
  }

  function showTip(ev, html) { tip.replaceChildren(...html); tip.hidden = false; moveTip(ev); }
  function moveTip(ev) {
    const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8);
    const y = ev.clientY + 16 + tip.offsetHeight > innerHeight ? ev.clientY - tip.offsetHeight - 10 : ev.clientY + 16;
    tip.style.left = x + "px"; tip.style.top = y + "px";
  }

  // Ranked horizontal bars, one hue (single series), value labels in text ink.
  function bars(rows, total) {
    const max = Math.max(...rows.map((r) => r.cost), 1e-9);
    const box = el("div", { class: "bars viz", role: "list" });
    for (const r of rows) {
      const row = el("div", { class: "row", role: "listitem", "aria-label": `${r.name}: ${usd(r.cost)}, ${pct(r.cost / total)}` },
        el("div", { class: "name", title: r.name }, r.name),
        el("div", { class: "track" }, el("div", { class: "bar", style: `width:${(r.cost / max) * 100}%` })),
        el("div", { class: "val" }, usd(r.cost)));
      const t = () => [el("b", {}, r.name),
        el("div", {}, `${usd(r.cost)} · ${pct(r.cost / total)} of run`),
        el("div", {}, `${r.calls} API calls · ${tok(r.output)} output tokens`),
        el("div", {}, `${tok(r.cache_read)} cache read · ${tok(r.cache_write_5m + r.cache_write_1h)} cache write`),
        r.seconds ? el("div", {}, `≈ ${dur(r.seconds)}`) : null].filter(Boolean);
      [...row.children].forEach((c) => {
        c.addEventListener("mouseenter", (e) => showTip(e, t()));
        c.addEventListener("mousemove", moveTip);
        c.addEventListener("mouseleave", () => (tip.hidden = true));
      });
      box.append(row);
    }
    return box;
  }

  function table(head, rows, numeric) {
    return el("div", { class: "scroll" }, el("table", { class: "t" },
      el("thead", {}, el("tr", {}, head.map((h, i) => el("th", { class: numeric.includes(i) ? "n" : null }, h)))),
      el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { class: numeric.includes(i) ? "n" : null }, c)))))));
  }

  const GROUP_NAMES = { setup: "Setup & reading feedback list", feedback: "Answering feedback", fetch: "Fetching candidates",
    rank: "Ranking candidates", paper: "Reading & writing papers", editorial: "Editor's note", render: "Rendering", report: "Usage report", reply: "Your reply to Claude", other: "Other" };

  async function show(file) {
    const d = $("detail");
    let r;
    try { r = await api(`/api/usage/${file}`); } catch (e) { d.replaceChildren(el("p", { class: "msg err" }, e.message)); return; }
    const t = r.totals, total = t.cost || 1e-9;
    const cw = t.cache_write_5m + t.cache_write_1h;
    const papers = r.phases.filter((p) => p.group === "paper");
    const kpi = (l, v, s) => el("div", { class: "kpi" }, el("div", { class: "l" }, l), el("div", { class: "v" }, v), s ? el("div", { class: "s" }, s) : null);
    const kids = [
      el("h2", { class: "sec" }, `${label(r.mode)} · ${when(r.started)}`),
      el("p", { class: "small muted", style: "margin-top:-.4rem" },
        `${r.source === "web" ? "Started from the Desk" : "Started in the terminal"} · ${models(r.models)}${r.effort ? " · effort " + r.effort : ""}`,
        r.issue_date ? [" · ", el("a", { href: `${r.issue_date}.html` }, `issue ${r.issue_date}`)] : null,
        " · ", el("a", { href: "#", onclick: (e) => { e.preventDefault(); navigator.clipboard && navigator.clipboard.writeText(`archive/${file.replace(/\.json$/, ".md")}`); e.target.textContent = "path copied"; } }, "copy report path")),
      el("div", { class: "kpis" },
        kpi("API-equivalent cost", usd(t.cost), r.reported_cost != null ? `Claude Code says ${usd(r.reported_cost)}` : "summed per call"),
        kpi("Duration", dur(r.duration_s), `${t.calls} API calls · ${t.tool_calls} tool calls`),
        kpi("Per paper", papers.length ? usd(papers.reduce((a, p) => a + p.cost, 0) / papers.length) : "–",
          papers.length ? `${papers.length} papers · ${pct(papers.reduce((a, p) => a + p.share, 0))} of run` : "no paper phases"),
        kpi("Output tokens", tok(t.output), `${tok(t.thinking)} of it thinking`),
        kpi("Context read", tok(t.cache_read + t.input + cw), `${tok(cw)} newly cached`)),
    ];
    const card = (title, ...body) => el("section", { class: "card" }, el("h3", {}, title), ...body);
    const groups = r.groups.filter((g) => g.cost > 0).sort((a, b) => b.cost - a.cost)
      .map((g) => ({ ...g, name: GROUP_NAMES[g.group] || g.group }));
    kids.push(card("Where the cost went", bars(groups, total),
      el("details", { class: "more" }, el("summary", {}, "Table view and every step"),
        table(["Step", "Calls", "Output", "Cache read", "Cache write", "Time", "Cost", "Share"],
          r.phases.map((p) => [p.label + (p.title ? ` — ${p.title}` : ""), p.calls, tok(p.output), tok(p.cache_read),
            tok(p.cache_write_5m + p.cache_write_1h), dur(p.seconds), usd(p.cost), pct(p.share)]), [1, 2, 3, 4, 5, 6, 7]))));
    if (papers.length) {
      const rows = [...papers].sort((a, b) => b.cost - a.cost).map((p) => ({ ...p, name: p.title || p.label }));
      kids.push(card("Per paper (reading it and writing its entry)", bars(rows, total)));
    }
    kids.push(card("What filled the context",
      el("p", { class: "small muted", style: "margin-top:0" }, "Everything a tool returns stays in context and is re-read (from cache) on every later call, so large results cost more than once. Sizes are estimates (≈ characters ÷ 4)."),
      table(["Step", "Tool", "What", "≈ tokens"], r.biggest_reads.map((b) => [b.phase, b.tool, el("code", { class: "w" }, b.what), tok(b.result_chars / 4)]), [3]),
      el("details", { class: "more" }, el("summary", {}, "By tool"),
        table(["Tool", "Calls", "Result size ≈ tokens", "Errors"], r.tools.map((x) => [x.tool, x.calls, tok(x.result_chars / 4), x.errors]), [1, 2, 3]))));
    kids.push(card("Priciest API calls",
      table(["#", "Step", "Doing", "Context", "Output", "Cost"],
        r.priciest_calls.map((c) => [c.n, c.phase, el("code", { class: "w" }, c.what.join("; ")), tok(c.context), tok(c.output), usd(c.cost)]), [0, 3, 4, 5])));
    if (r.notes && r.notes.length) kids.push(el("ul", { class: "notes" }, r.notes.map((n) => el("li", {}, n))));
    d.replaceChildren(...kids);
  }

  init();
})();
