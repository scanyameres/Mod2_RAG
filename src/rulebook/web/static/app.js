// Shared browser code. Pages are drawn on the server; this file only adds:
// - Rulebook.follow(runId, handlers): follow a run's events (Server-Sent Events). The browser
//   reconnects by itself after a network drop and resumes after the last event it saw, so
//   nothing is lost; a reload simply follows the same run again from the start.
// - tabs: any [role=tab][data-t] button shows the element with that id and hides its siblings.
{
  const follow = (runId, on = {}) => {
    const source = new EventSource(`/runs/${encodeURIComponent(runId)}/events`);
    // The server's failure event is called "failed" (an EventSource fires its own "error" on every
    // dropped connection, after which it reconnects by itself); handlers still use on.error.
    const types = ["status", "stage", "tool_call", "tool_result", "delta", "usage", "progress", "blocked", "decision", "item", "failed", "done", "end"];
    for (const type of types) {
      source.addEventListener(type, (e) => {
        let data = {};
        try { data = JSON.parse(e.data || "{}"); } catch { data = {}; }
        const name = type === "failed" ? "error" : type;
        if (type === "failed") data.text = (window.RulebookFailures || {})[data.code] || data.text;
        if (on[name]) on[name](data);
        if (on.any) on.any(name, data);
        if (type === "done" || type === "failed" || type === "end") source.close();
      });
    }
    source.onerror = () => { if (on.offline) on.offline(); };  // connection lost: the browser retries
    return source;
  };

  const bindTabs = (root = document) => {
    for (const tab of root.querySelectorAll("[role=tab][data-t]")) {
      tab.addEventListener("click", () => {
        const group = tab.closest("[role=tablist]");
        for (const other of group.querySelectorAll("[role=tab][data-t]")) {
          const selected = other === tab;
          other.setAttribute("aria-selected", selected);
          const panel = document.getElementById(other.dataset.t);
          if (panel) panel.classList.toggle("hide", !selected);
        }
      });
    }
  };

  // The source drawer (base.html): content loaded into #drawer or #drawer-body opens it;
  // the close button and Escape close it.
  const drawer = () => document.getElementById("drawer");
  const closeDrawer = () => { const d = drawer(); if (d) d.classList.add("hide"); };
  document.addEventListener("htmx:afterSwap", (e) => {
    const target = e.detail.target;
    if (target && (target.id === "drawer" || target.id === "drawer-body")) {
      drawer().classList.remove("hide");
      document.getElementById("drawer-close")?.focus();
    }
  });
  document.addEventListener("htmx:beforeSwap", (e) => {
    // Links aimed at #drawer fill its body, keeping the close button.
    if (e.detail.target && e.detail.target.id === "drawer") {
      e.detail.target = document.getElementById("drawer-body");
    }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
  document.addEventListener("click", (e) => { if (e.target.id === "drawer-close") closeDrawer(); });

  window.Rulebook = { follow, bindTabs, closeDrawer };
  document.addEventListener("DOMContentLoaded", () => bindTabs());
}
