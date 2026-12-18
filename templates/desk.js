// Desk: start /daily-paper runs, watch them live, see open feedback.
(() => {
  const { el, api, usd, dur, when, modelName } = DP;
  const app = document.getElementById("app");
  if (DP.offline) return DP.needServer(app);
  const $ = (id) => document.getElementById(id);
  let watching = null, since = 0, timer = null, startedAt = null, shown = null;

  async function init() {
    let o;
    try { o = await api("/api/options"); } catch { return DP.needServer(app); }
    $("o-papers").placeholder = o.defaults.papers;
    for (const [id, name] of Object.entries(o.models)) $("o-model").append(el("option", { value: id, text: name }));
    for (const e of o.efforts) $("o-effort").append(el("option", { value: e, text: e || "default" }));
    if (!o.claude_found) msg("Can't find the claude command on this computer, so runs can't start.", "err");
    $("go-full").onclick = () => start("full");
    $("go-respond").onclick = () => start("respond");
    $("cur-stop").onclick = stop;
    $("cur-reply").addEventListener("submit", (e) => { e.preventDefault(); reply(); });
    $("reply-text").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) reply(); });
    $("retry").onclick = retry;
    const r = await api("/api/runs");
    renderRuns(r.runs);
    if (r.active) watch(r.active.id);
    else if (r.runs[0]) watch(r.runs[0].id, true);
    loadInbox();
  }

  function msg(t, cls = "") { const m = $("launch-msg"); m.textContent = t; m.className = "msg small " + cls; }

  async function start(mode) {
    const body = { mode, model: $("o-model").value, effort: $("o-effort").value };
    if (mode === "full") {
      if ($("o-papers").value) body.papers = Number($("o-papers").value);
      if ($("o-depth").value) body.depth = $("o-depth").value;
    }
    setBusy(true);
    try {
      const m = await api("/api/runs", { method: "POST", body });
      msg("");
      watch(m.id);
      DP.refreshNav();
    } catch (e) { msg(e.message, "err"); setBusy(false); }
  }

  async function stop() {
    if (!watching || !confirm("Stop this run? Work done so far stays; the issue may be incomplete.")) return;
    try { await api(`/api/runs/${watching}/stop`, { method: "POST", body: {} }); } catch (e) { msg(e.message, "err"); }
  }

  function setBusy(b) { $("go-full").disabled = b; $("go-respond").disabled = b; $("reply-send").disabled = b; $("retry").disabled = b; }

  function replyMsg(t, cls = "") { const m = $("reply-msg"); m.textContent = t; m.className = "msg small " + cls; }

  async function reply() {
    const message = $("reply-text").value.trim();
    if (!message || !shown) return;
    setBusy(true);
    try {
      const m = await api("/api/runs", { method: "POST", body: { reply_to: shown.id, message } });
      $("reply-text").value = ""; replyMsg("");
      watch(m.id);
      DP.refreshNav();
    } catch (e) { replyMsg(e.message, "err"); setBusy(false); }
  }

  function modeLabel(mode) {
    return { full: "Daily issue", respond: "Feedback replies", import: "Shared issue" }[mode] || mode;
  }

  async function retry() {
    if (!shown) return;
    const body = { mode: shown.mode, model: shown.model || "", effort: shown.effort || "" };
    if (!shown.reply_to) {
      const p = /--papers (\d+)/.exec(shown.prompt || ""), d = /--depth (\w+)/.exec(shown.prompt || "");
      if (p) body.papers = Number(p[1]);
      if (d) body.depth = d[1];
      const g = /^\/daily-paper import (\S+)/.exec(shown.prompt || "");  // same saved guide
      if (g) body.guide = g[1];
    }
    if (!confirm("Start a fresh run with the same settings? (Claude won't see what happened in this one.)")) return;
    setBusy(true);
    try { const m = await api("/api/runs", { method: "POST", body }); watch(m.id); DP.refreshNav(); }
    catch (e) { replyMsg(e.message, "err"); setBusy(false); }
  }

  function problemPanel(r) {
    const box = $("cur-problem");
    const show = r.problem || (r.slow_steps || []).length || (r.tool_errors || []).length || (r.denied || []).length;
    box.hidden = !show || r.status === "running";
    if (box.hidden) return;
    const list = (title, items) => items && items.length
      ? [el("div", { class: "ptitle" }, title), el("ul", {}, items.map((x) => el("li", {}, el("code", { class: "w" }, x))))] : [];
    const raw = (name, label) => el("a", { href: `/api/runs/${r.id}/${name}`, target: "_blank", rel: "noopener" }, label);
    box.replaceChildren(...[
      el("div", { class: "ptitle big" }, r.problem ? "What went wrong" : "Worth knowing"),
      r.problem ? el("p", {}, r.problem) : null,
      ...list("Slow steps", r.slow_steps),
      ...list("Tool errors", r.tool_errors),
      ...list("Blocked (not pre-approved for web runs)", r.denied),
      r.stderr_tail ? el("details", {}, el("summary", {}, "Claude Code error output"), el("pre", {}, r.stderr_tail)) : null,
      el("div", { class: "small muted" }, "Raw logs: ", raw("events.jsonl", "progress"), " · ", raw("stream.jsonl", "full stream"),
        " · ", raw("stderr.txt", "stderr"), r.exit_code != null ? ` · exit code ${r.exit_code}` : "",
        r.result_subtype ? ` · result: ${r.result_subtype}` : "")].filter((x) => x != null));
  }

  function watch(id, quiet) {
    watching = id; since = 0;
    $("cur-log").replaceChildren();
    $("current").hidden = false;
    clearTimeout(timer);
    poll(quiet);
  }

  async function poll() {
    let r;
    try { r = await api(`/api/runs/${watching}?since=${since}`); } catch { timer = setTimeout(poll, 3000); return; }
    since = r.event_count;
    const log = $("cur-log");
    const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
    for (const ev of r.events) {
      if (ev.kind === "text" && ev.text.length > 220) ev.text = ev.text.split("\n")[0].slice(0, 220) + " …";
      const prefix = ev.kind === "phase" ? "▸ " : ev.kind === "tool" ? "  · " : "";
      log.append(el("div", { class: ev.kind, title: when(ev.ts) }, prefix + ev.text));
    }
    if (stick) log.scrollTop = log.scrollHeight;
    shown = r;
    $("cur-title").textContent = (r.reply_to ? "Reply · " : "") + modeLabel(r.mode);
    $("cur-status").textContent = r.status; $("cur-status").className = "pill " + r.status;
    $("cur-phase").textContent = r.status === "running" ? `Phase: ${r.phase || "starting"}` : "";
    $("cur-meta").textContent = `${r.prompt} · ${modelName(r.model)}${r.effort ? " · effort " + r.effort : ""} · started ${when(r.started)}`;
    const running = r.status === "running";
    $("cur-stop").hidden = !running;
    setBusy(running);
    startedAt = new Date(r.started);
    $("cur-elapsed").textContent = running ? dur((Date.now() - startedAt) / 1000) : (r.ended ? dur((new Date(r.ended) - startedAt) / 1000) : "");
    problemPanel(r);
    $("cur-reply").hidden = running || !r.session_id;
    if (!running && r.problem && !$("reply-text").value && document.activeElement !== $("reply-text")) {
      $("reply-text").placeholder = r.status === "incomplete"
        ? "e.g. Carry on from where you stopped and finish the issue." : $("reply-text").placeholder;
    }
    const sum = $("cur-summary");
    sum.hidden = !r.summary; sum.replaceChildren(...md(r.summary || ""));
    const links = $("cur-links"); links.replaceChildren();
    if (!running) {
      if (r.issue_date) links.append(el("a", { class: "btn small primary", href: `${r.issue_date}.html` }, "Open the issue"));
      if (r.usage_file) links.append(el("a", { class: "btn small", href: `usage.html#${r.usage_file}` }, `Usage: ${usd(r.cost)}`));
    }
    if (running) timer = setTimeout(poll, 1500);
    else { DP.refreshNav(); loadInbox(); api("/api/runs").then((x) => renderRuns(x.runs)); }
  }

  // Tiny, safe Markdown for the run summary: paragraphs, "- " lists, **bold**, `code`.
  function inlineMd(s) {
    const out = [];
    for (const part of s.split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
      if (/^\*\*.+\*\*$/.test(part)) out.push(el("b", {}, part.slice(2, -2)));
      else if (/^`.+`$/.test(part)) out.push(el("code", {}, part.slice(1, -1)));
      else if (part) out.push(part);
    }
    return out;
  }
  function md(text) {
    const blocks = [];
    for (const chunk of text.trim().split(/\n\s*\n/)) {
      const lines = chunk.split("\n");
      if (lines.every((l) => /^\s*[-*] /.test(l))) blocks.push(el("ul", {}, lines.map((l) => el("li", {}, inlineMd(l.replace(/^\s*[-*] /, ""))))));
      else blocks.push(el("p", {}, inlineMd(lines.join(" "))));
    }
    return blocks;
  }

  function renderRuns(runs) {
    const tb = $("runs").querySelector("tbody"); tb.replaceChildren();
    if (!runs.length) tb.append(el("tr", {}, el("td", { colspan: 6, class: "muted" }, "No runs yet.")));
    for (const r of runs) {
      const t = r.ended ? (new Date(r.ended) - new Date(r.started)) / 1000 : null;
      tb.append(el("tr", { class: "click" + (r.id === watching ? " sel" : ""), onclick: () => watch(r.id) },
        el("td", {}, when(r.started)), el("td", {}, (r.reply_to ? "↳ Reply · " : "") + modeLabel(r.mode)),
        el("td", {}, modelName(r.model) + (r.effort ? ` · ${r.effort}` : "")),
        el("td", {}, el("span", { class: "pill " + r.status }, r.status)),
        el("td", { class: "n" }, dur(t)), el("td", { class: "n" }, usd(r.cost))));
    }
  }

  async function loadInbox() {
    const box = $("inbox");
    let d;
    try { d = await api("/api/feedback/open"); } catch { box.textContent = "Couldn't load feedback."; return; }
    box.replaceChildren();
    const comments = d.items.filter((i) => i.text), ratings = d.items.filter((i) => !i.text);
    $("inbox-count").textContent = d.items.length ? `${comments.length} comment(s), ${ratings.length} rating(s)` : "";
    if (!d.items.length) { box.append(el("p", { class: "muted small", style: "margin:0" }, "Nothing waiting. Comments you leave on an issue show up here until Claude answers them.")); return; }
    for (const i of comments) {
      const where = i.paper_id ? (i.paper_title || i.paper_id) : "the issue in general";
      box.append(el("div", { class: "item" },
        el("div", { class: "ctx" }, `${when(i.ts)} · `, el("a", { href: `${i.issue}.html` }, `${i.issue}: ${where}`),
          i.rating ? ` · rated ${i.rating}/5` : ""),
        el("div", {}, i.text)));
    }
    if (ratings.length) box.append(el("p", { class: "small muted", style: "margin:.6rem 0 0" },
      `Plus ${ratings.length} star rating(s) Claude will learn from: ` + ratings.map((r) => `${r.rating}★`).join(" ")));
  }

  init();
})();
