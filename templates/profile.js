// Profile editor: a form over profile.md plus a raw editor. Saves through /api/profile.
(() => {
  const { el, api } = DP;
  const app = document.getElementById("app");
  if (DP.offline) return DP.needServer(app);
  const $ = (id) => document.getElementById(id);
  let state = null, tab = "form", dirty = false;

  const csv = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);
  function msg(t, cls = "") { $("msg").textContent = t; $("msg").className = "msg small " + cls; }

  function topicRow(t) {
    const row = el("div", { class: "topic" },
      el("label", { class: "f" }, "Topic", el("input", { "data-t": "name", value: t.name })),
      el("label", { class: "f" }, "Weight", el("select", { "data-t": "weight" },
        ["high", "medium", "low"].map((w) => el("option", { value: w, selected: w === t.weight }, w)))),
      el("label", { class: "f wide" }, "Keywords", el("textarea", { "data-t": "keywords" }, t.keywords.join(", ")),
        el("span", { class: "hint" }, "comma-separated")),
      el("label", { class: "f wide" }, "Notes", el("input", { "data-t": "notes", value: t.notes || "" })),
      el("button", { class: "btn small danger rm wide", type: "button", onclick: () => { row.remove(); touch(); } }, "Remove topic"));
    return row;
  }

  function fill(p) {
    state = p;
    const s = p.struct, c = s.config;
    document.querySelectorAll("[data-c]").forEach((i) => {
      const v = c[i.dataset.c];
      i.value = Array.isArray(v) ? v.join(", ") : (v ?? "");
    });
    $("topics").replaceChildren(...s.topics.map(topicRow));
    document.querySelectorAll("[data-l]").forEach((i) => (i.value = (s[i.dataset.l] || []).join(", ")));
    $("significance").value = s.significance.join("\n");
    $("learned").value = s.learned || "";
    $("raw").value = p.raw;
    const w = $("warns");
    const all = [...(p.errors || []).map((e) => "Problem: " + e), ...(p.warnings || [])];
    w.hidden = !all.length; w.replaceChildren(...all.map((x) => el("div", {}, x)));
    dirty = false;
  }

  function collect() {
    const cfg = { ...state.struct.config };
    document.querySelectorAll("[data-c]").forEach((i) => {
      const k = i.dataset.c;
      cfg[k] = k === "depth" ? i.value : k === "arxiv_categories" ? csv(i.value) : (i.value === "" ? null : Number(i.value));
    });
    const topics = [...$("topics").children].map((r) => ({
      name: r.querySelector('[data-t="name"]').value.trim(),
      weight: r.querySelector('[data-t="weight"]').value,
      keywords: csv(r.querySelector('[data-t="keywords"]').value),
      notes: r.querySelector('[data-t="notes"]').value.trim(),
    })).filter((t) => t.name);
    const out = { config: cfg, topics, significance: $("significance").value.split("\n").map((x) => x.trim()).filter(Boolean),
                  learned: $("learned").value };
    document.querySelectorAll("[data-l]").forEach((i) => (out[i.dataset.l] = csv(i.value)));
    return out;
  }

  function touch() { dirty = true; msg("Unsaved changes", "warn"); }

  async function load() {
    try { fill(await api("/api/profile")); msg(""); } catch (e) { DP.needServer(app); }
  }

  async function save() {
    $("save").disabled = true;
    try {
      const p = tab === "raw"
        ? await api("/api/profile", { method: "PUT", body: { raw: $("raw").value, version: state.version } })
        : await api("/api/profile/form", { method: "PUT", body: { struct: collect(), version: state.version } });
      fill(p);
      msg("Saved. The next run uses it.", "ok");
    } catch (e) {
      if (e.status === 409 && e.data.current) {
        msg(e.message, "err");
        if (confirm(e.message + "\n\nLoad the latest version now? Your unsaved edits will be lost.")) fill(e.data.current);
      } else msg(e.message, "err");
    } finally { $("save").disabled = false; }
  }

  function switchTab(t) {
    if (t === tab) return;
    if (dirty && !confirm("Switching tabs discards unsaved changes. Continue?")) return;
    if (dirty) fill(state);
    tab = t;
    document.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === t)));
    document.querySelectorAll("[data-panel]").forEach((p) => (p.hidden = p.dataset.panel !== t));
    msg("");
  }

  document.querySelectorAll("[data-tab]").forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));
  $("add-topic").onclick = () => { const r = topicRow({ name: "", weight: "medium", keywords: [], notes: "" }); $("topics").append(r); r.querySelector("input").focus(); touch(); };
  app.addEventListener("input", touch);
  $("save").onclick = save;
  $("revert").onclick = () => { if (!dirty || confirm("Discard your unsaved changes?")) { fill(state); msg(""); } };
  window.addEventListener("beforeunload", (e) => { if (dirty) e.preventDefault(); });
  document.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); save(); } });
  load();
})();
