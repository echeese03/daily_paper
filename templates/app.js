// Daily Paper: ratings and comments. Talks to scripts/serve.py (same origin).
(() => {
  const ISSUE = document.body.dataset.issue;
  const widgets = [...document.querySelectorAll(".fb")];
  const banner = document.getElementById("fb-banner");
  if (!ISSUE || !widgets.length) return;

  const offline = (msg) => {
    banner.hidden = false;
    banner.innerHTML = msg;
    widgets.forEach((w) => w.querySelectorAll("button, textarea").forEach((el) => (el.disabled = true)));
  };
  if (location.protocol === "file:") {
    offline("Ratings and comments are saved through the local server. Run " +
      "<code>python scripts/serve.py</code> and open <code>http://localhost:8787</code> to leave feedback.");
    return;
  }

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const when = (ts) => new Date(ts).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

  function setStars(w, v) {
    w.querySelectorAll(".stars button").forEach((b) => {
      const on = Number(b.dataset.v) <= v;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", String(Number(b.dataset.v) === v));
    });
  }

  function renderThread(w, items) {
    const t = w.querySelector(".thread");
    t.replaceChildren();
    items.filter((i) => i.text).forEach((i) => {
      const box = el("div", "item");
      const q = el("blockquote");
      q.append(el("span", null, i.text));
      box.append(q);
      if (i.response && (i.response.text || i.response.changes.length)) {
        const r = el("div", "reply");
        r.append(el("span", "who", "Claude"));
        if (i.response.text) r.append(document.createTextNode(i.response.text));
        if (i.response.changes.length) {
          const ul = el("ul", "changes");
          i.response.changes.forEach((c) => ul.append(el("li", null, c)));
          r.append(ul);
        }
        box.append(r);
      } else {
        box.append(el("div", "status open",
          `Sent ${when(i.ts)} · Claude will reply when you run /daily-paper respond, or in the next issue.`));
      }
      t.append(box);
    });
  }

  async function load() {
    let data;
    try {
      const r = await fetch(`/api/feedback?issue=${ISSUE}`);
      if (!r.ok) throw new Error(r.status);
      data = await r.json();
    } catch (e) {
      offline("The feedback server isn't answering, so ratings and comments can't be saved right now. Start it with <code>python scripts/serve.py</code>.");
      return;
    }
    widgets.forEach((w) => {
      const pid = w.dataset.paper || null;
      const mine = data.items.filter((i) => (i.paper_id || null) === pid);
      const rated = mine.filter((i) => i.rating != null).sort((a, b) => a.ts.localeCompare(b.ts)).pop();
      setStars(w, rated ? rated.rating : 0);
      renderThread(w, mine.sort((a, b) => a.ts.localeCompare(b.ts)));
    });
  }

  async function post(body) {
    const r = await fetch("/api/feedback", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ issue: ISSUE, ...body }),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
    return r.json();
  }

  widgets.forEach((w) => {
    const pid = w.dataset.paper || null;
    const saved = w.querySelector(".saved");
    const flash = (msg) => { saved.textContent = msg; setTimeout(() => (saved.textContent = ""), 2500); };
    w.querySelectorAll(".stars button").forEach((b) =>
      b.addEventListener("click", async () => {
        const v = Number(b.dataset.v);
        setStars(w, v);
        try { await post({ paper_id: pid, rating: v }); flash("Saved"); }
        catch (e) { flash("Not saved: " + e.message); }
      }));
    const form = w.querySelector("form");
    const ta = form.querySelector("textarea");
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const text = ta.value.trim();
      if (!text) return;
      form.querySelector("button").disabled = true;
      try { await post({ paper_id: pid, text }); ta.value = ""; await load(); flash("Sent"); }
      catch (e) { flash("Not sent: " + e.message); }
      finally { form.querySelector("button").disabled = false; }
    });
    ta.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) form.requestSubmit();
    });
  });

  load();
})();
