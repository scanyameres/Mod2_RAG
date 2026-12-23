// The Ask page (templates/ask_page.html). The server draws everything; this file only:
// - follows a running answer (.live[data-run]) with Rulebook.follow: status line, live steps,
//   streamed text, the flow diagram's running box; Stop cancels the run;
// - when the answer is done, fetches the conversation again and swaps the page's main area
//   (the stored answer with references, search steps, workspace, costs);
// - draws decision diagrams with Mermaid (loaded from a CDN only when there is one);
// - small helpers: example questions, Enter to send, clearing the field after sending, the
//   "no corpus switched on" warning.
{
  const $ = (sel, root = document) => root.querySelector(sel);
  const texts = () => { try { return JSON.parse($("#ask-texts").textContent); } catch { return { stages: {}, tools: {} }; } };
  const flash = (kind, text) => { const d = document.createElement("div"); d.className = `flash ${kind}`; d.setAttribute("role", "alert"); d.textContent = text; return d; };

  // --- Flow diagram (live) ---
  const flowBox = () => $("[data-flow-live]");
  const resetFlow = () => {
    const f = flowBox(); if (!f) return;
    for (const n of f.querySelectorAll(".flow-node")) n.classList.remove("active", "done", "recent");
    f.querySelector('[data-stage="you"]')?.classList.add("done");
  };
  const setStage = (stage) => {
    const f = flowBox(); if (!f) return;
    for (const n of f.querySelectorAll(".flow-node.active")) { n.classList.remove("active"); n.classList.add("done", "recent"); }
    const n = f.querySelector(`[data-stage="${stage}"]`);
    if (n && !n.classList.contains("off")) { n.classList.remove("done", "recent"); n.classList.add("active"); }
  };
  const endFlow = () => { const f = flowBox(); if (f) for (const n of f.querySelectorAll(".flow-node.active")) { n.classList.remove("active"); n.classList.add("done"); } };

  // --- Sending ---
  const setBusy = (busy) => { const b = $("#ask-form button.pri"); if (b) b.disabled = busy; };

  // --- "New" dots on the output tabs: content that changed since the visitor last looked ---
  // Each tab carries a version of its content (data-v). The version last seen is kept per
  // conversation in localStorage; a tab whose version differs gets a dot until it is opened.
  const markNew = (root = document) => {
    const conversation = (location.pathname.match(/^\/c\/(\d+)/) || [])[1];
    if (!conversation) return;
    for (const tab of root.querySelectorAll("[role=tab][data-v]")) {
      const key = `rb-seen:${conversation}:${tab.dataset.t}`;
      const see = () => { try { localStorage.setItem(key, tab.dataset.v); } catch {} tab.querySelector(".newdot")?.remove(); };
      let seen = null;
      try { seen = localStorage.getItem(key); } catch {}
      if (tab.getAttribute("aria-selected") === "true" || seen === null) see();  // first visit: nothing is "new"
      else if (seen !== tab.dataset.v && !tab.querySelector(".newdot")) {
        const dot = document.createElement("span");
        dot.className = "newdot"; dot.title = tab.dataset.new; dot.setAttribute("aria-label", tab.dataset.new);
        tab.appendChild(dot);
      }
      tab.addEventListener("click", see);
    }
  };

  // --- After an answer: draw the stored conversation again ---
  const refresh = async (conversationId) => {
    const selected = $("[role=tab][aria-selected=true]")?.dataset.t;
    const knobsOpen = $("details.knobs")?.open;
    const response = await fetch(`/c/${conversationId}`, { headers: { "Accept": "text/html" } });
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const fresh = page.getElementById("ask-main"), old = $("#ask-main");
    if (!fresh || !old) return;
    old.replaceWith(fresh);
    if (window.htmx) htmx.process(fresh);
    Rulebook.bindTabs(fresh);
    if (location.pathname !== `/c/${conversationId}`) history.replaceState(null, "", `/c/${conversationId}`);
    if (selected) fresh.querySelector(`[data-t="${selected}"]`)?.click();
    markNew(fresh);
    if (knobsOpen) { const k = $("details.knobs", fresh); if (k) k.open = true; }
    init(fresh);
    $("#chat .msg.a:last-of-type")?.scrollIntoView({ block: "nearest" });
  };

  // --- Following a running answer ---
  const follow = (box) => {
    if (box.dataset.following) return;
    box.dataset.following = "1";
    const T = texts();
    const status = $(".live-status", box), steps = $(".live-steps", box), out = $(".live-text", box), problem = $(".live-problem", box);
    const question = box.previousElementSibling?.classList.contains("u") ? box.previousElementSibling.textContent : "";
    let text = "";
    resetFlow();
    setBusy(true);
    const stopLive = () => { $(".status", box)?.classList.add("hide"); endFlow(); setBusy(false); };
    const giveBack = () => { const q = $("#question"); if (q && !q.value) q.value = question; };
    const step = (line) => { const li = document.createElement("li"); li.textContent = line; steps.appendChild(li); };

    Rulebook.follow(box.dataset.run, {
      stage: (d) => { setStage(d.stage); if (T.stages[d.stage]) status.textContent = T.stages[d.stage]; },
      tool_call: (d) => { text = ""; out.textContent = ""; step(`${T.tools[d.tool] || d.tool}: ${d.text}`); },
      tool_result: (d) => {
        if (d.sources && d.sources.length) step(`${T.found}: ` + d.sources.map((s) => `[${s.number}] ${s.title || s.file_name}${s.page ? `, ${T.page} ${s.page}` : ""}`).join(" · "));
        else if (d.text) step(d.text.replace(/\*\*|`/g, ""));  // translated by the server; Markdown marks dropped
      },
      delta: (d) => { text += d.text; out.textContent = text; },
      blocked: (d) => { stopLive(); problem.appendChild(flash("warn", d.text || T.failed)); giveBack(); },
      // A failed run (its question was removed): say why and give the question back.
      error: (d) => { stopLive(); problem.appendChild(flash("err", d.text || T.failed)); giveBack(); },
      done: (d) => { if (!d.blocked) refresh(box.dataset.conversation); },
      end: () => refresh(box.dataset.conversation),
      // Connection lost: not a failure. The browser reconnects by itself and the run goes on.
      offline: () => { status.textContent = T.offline; },
    });
    $(".live-cancel", box)?.addEventListener("click", (e) => {
      e.target.disabled = true;
      status.textContent = T.stopping;
      fetch(`/runs/${encodeURIComponent(box.dataset.run)}/cancel`, { method: "POST" });
    });
  };

  // --- Decision diagrams (Mermaid, from the CDN, only when needed) ---
  let mermaidReady = null;
  const drawDiagrams = async (root) => {
    const sources = root.querySelectorAll(".mermaid-src");
    if (!sources.length) return;
    try {
      mermaidReady = mermaidReady || import($("#ask-main").dataset.mermaid).then((m) => {
        m.default.initialize({ startOnLoad: false, theme: "base", securityLevel: "strict",
          flowchart: { useMaxWidth: true, htmlLabels: true, wrappingWidth: 220 } });
        return m.default;
      });
      const mermaid = await mermaidReady;
      let i = 0;
      for (const src of sources) {
        const out = src.nextElementSibling;
        try { out.innerHTML = (await mermaid.render(`dia${Date.now()}${i++}`, src.textContent)).svg; out.classList.remove("note"); }
        catch (error) { console.warn(error); out.textContent = texts().diagram_failed; }
      }
    } catch (error) {
      console.warn(error);
      for (const src of sources) src.nextElementSibling.textContent = texts().diagram_failed;
    }
  };

  // --- Page set-up (also after a swap) ---
  const init = (root = document) => {
    for (const box of root.querySelectorAll(".live[data-run]")) follow(box);
    drawDiagrams(root);
  };

  document.addEventListener("click", (e) => {
    const example = e.target.closest("[data-example]");
    if (!example) return;
    const q = $("#question");
    q.value = example.dataset.example;
    $("#ask-form").requestSubmit();
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.id === "question" && e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $("#ask-form").requestSubmit();
    }
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    if (e.detail.elt.id === "ask-form" && e.detail.successful && !e.detail.xhr.getResponseHeader("HX-Retarget")) {
      $("#question").value = "";
      $("#ask-notice").textContent = "";
      $(".welcome")?.remove();
    }
  });
  // The "all corpora switched off" warning follows the checkboxes (it is also checked on asking).
  document.addEventListener("change", (e) => {
    if (e.target.name !== "corpora") return;
    const any = [...document.querySelectorAll('#ask-form input[name="corpora"]')].some((c) => c.checked);
    $("#no-corpora")?.classList.toggle("hide", any);
  });
  document.addEventListener("htmx:afterSwap", (e) => { if (e.detail.target.id === "chat") init(e.detail.target); });
  document.addEventListener("DOMContentLoaded", () => { init(); markNew(); });
}
