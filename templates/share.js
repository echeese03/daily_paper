// Daily Paper: share an issue as a guide, and import a friend's guide (Claude builds it).
// Talks to scripts/serve.py (same origin). Uses DP from ui.js.
(() => {
  const { el, api, offline } = window.DP;
  const ISSUE = document.body.dataset.issue;

  function modal(title, ...content) {
    const close = () => d.close();
    const d = el("dialog", { class: "modal", "aria-label": title },
      el("div", { class: "modal-head" }, el("h3", { text: title }),
        el("button", { type: "button", class: "x", "aria-label": "Close", onclick: close, text: "×" })),
      ...content);
    d.addEventListener("close", () => d.remove());
    d.addEventListener("click", (e) => { if (e.target === d) close(); });  // click on the backdrop
    document.body.append(d);
    d.showModal();
    return d;
  }

  function serverOnly(title) {
    modal(title, el("p", {}, "Sharing and importing go through the local server. Run ",
      el("code", { text: "python scripts/serve.py" }), " and open ", el("code", { text: "http://localhost:8787" }), "."));
  }

  async function copy(text, btn) {
    try { await navigator.clipboard.writeText(text); }
    catch {  // http:// on another device has no clipboard API: fall back to a selection copy
      const t = el("textarea", { style: "position:fixed;opacity:0" }); t.value = text;
      document.body.append(t); t.select(); document.execCommand("copy"); t.remove();
    }
    const old = btn.textContent; btn.textContent = "Copied ✓";
    setTimeout(() => (btn.textContent = old), 1500);
  }

  // ------------------------------------------------------------ share

  function openShare() {
    if (offline) return serverOnly("Share this issue");
    const url = `/api/issues/${encodeURIComponent(ISSUE)}/guide.md`;
    const ta = el("textarea", { class: "share-text", readonly: true, "aria-label": "Guide to this issue", text: "Loading…" });
    const copyBtn = el("button", { type: "button", class: "btn primary", text: "Copy guide", disabled: true });
    fetch(url).then(async (r) => {
      const t = await r.text();
      if (!r.ok) throw new Error((JSON.parse(t || "{}").error) || `HTTP ${r.status}`);
      ta.value = t; copyBtn.disabled = false;
      copyBtn.onclick = () => copy(t, copyBtn);
    }).catch((e) => { ta.value = `Couldn't load it: ${e.message}`; });
    modal("Share this issue",
      el("div", { class: "modal-pane" },
        el("p", { text: "Send your friend a guide to this issue: the papers, the figures worth showing and the key takeaways. Their Daily Paper's Claude rereads each paper and writes the issue for their own interests." }),
        el("p", { class: "hint", text: "Your “why it matters to you” notes, scores, ratings, comments and replies are left out." }),
        ta,
        el("div", { class: "row" }, copyBtn,
          el("a", { class: "btn", href: `${url}?download=1`, download: `daily-paper-guide-${ISSUE}.md`, text: "Download .md" }))));
  }

  // ------------------------------------------------------------ import

  function openImport() {
    if (offline) return serverOnly("Import an issue");
    const file = el("input", { type: "file", accept: ".md,.markdown,.txt,.json", "aria-label": "Guide file" });
    const paste = el("textarea", { class: "share-text", placeholder: "…or paste the guide here", "aria-label": "Pasted guide" });
    const from = el("input", { type: "text", maxlength: "60", placeholder: "e.g. Sam", "aria-label": "Shared by" });
    const status = el("p", { class: "status", "aria-live": "polite" });
    const go = el("button", { type: "submit", class: "btn primary", text: "Build it with Claude" });
    const form = el("form", { class: "import-form" },
      el("label", { class: "f" }, "Guide from a friend's Share button", file),
      paste,
      el("label", { class: "f" }, "Shared by (optional)", from),
      el("p", { class: "hint", text: "Claude reads each paper and writes a new, separate issue for your interests. It runs like a daily issue (you can watch it on the Desk) and doesn't change your profile, your other issues or which papers you've seen." }),
      el("div", { class: "row" }, go), status);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      let text = paste.value.trim();
      if (file.files[0]) text = await file.files[0].text();
      if (!text) { status.textContent = "Choose a file or paste the guide first."; return; }
      go.disabled = true; status.textContent = "Starting…";
      try {
        const r = await api("/api/import", { method: "POST", body: { text, shared_by: from.value.trim() } });
        status.textContent = r.issue ? "You've already built this guide. Opening that issue…" : "Claude is building it. Opening the Desk…";
        location.href = r.url;
      } catch (err) {
        status.textContent = `Import failed: ${err.message}`;
        go.disabled = false;
      }
    });
    modal("Import a friend's issue", form);
  }

  document.querySelectorAll("[data-share]").forEach((b) => (b.onclick = openShare));
  document.querySelectorAll("[data-import]").forEach((b) => (b.onclick = openImport));
})();
