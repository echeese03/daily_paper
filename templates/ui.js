// Shared helpers for the Daily Paper pages, plus the nav badge (open comments) and
// the "running" dot. Talks to scripts/serve.py on the same origin.
window.DP = (() => {
  const el = (tag, attrs, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat()) if (c != null) n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return n;
  };
  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    const r = await fetch(path, init);
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(data.error || `HTTP ${r.status}`); e.status = r.status; e.data = data; throw e; }
    return data;
  }
  const offline = location.protocol === "file:";
  const usd = (x) => x == null ? "–" : x < 10 ? `$${x.toFixed(3)}` : `$${x.toFixed(2)}`;
  const tok = (n) => { n = Number(n || 0); return n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : `${Math.round(n)}`; };
  const dur = (s) => { if (!s) return "–"; s = Math.round(s); return s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`; };
  const when = (ts) => ts ? new Date(ts).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "–";
  const modelName = (m) => ({ "claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-haiku-5-5": "Haiku 5.5", "claude-fable-5-2": "Fable 5.2" })[m] || m || "default";
  function needServer(container) {
    container.replaceChildren(el("div", { class: "banner" },
      "This page needs the local server. Run ", el("code", { text: "python scripts/serve.py" }),
      " and open ", el("code", { text: "http://localhost:8787/" + location.pathname.split("/").pop() }), "."));
  }
  async function refreshNav() {
    if (offline) return;
    try {
      const s = await api("/api/status");
      document.querySelectorAll("[data-badge]").forEach((b) => { b.hidden = !s.open; b.textContent = s.open; b.title = `${s.open} comment(s) waiting for a reply`; });
      document.querySelectorAll("[data-run-dot]").forEach((d) => (d.hidden = !s.running));
      return s;
    } catch { return null; }
  }
  refreshNav();
  return { el, api, offline, usd, tok, dur, when, modelName, needServer, refreshNav };
})();
