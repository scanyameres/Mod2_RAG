// Library page: show the add-document box, and follow a running ingest/embed run
// (Rulebook.follow, static/app.js); when it ends, reload the list.
{
  const add = document.getElementById("lib-add");
  const box = document.getElementById("lib-addbox");
  if (add && box) {
    add.addEventListener("click", () => {
      const open = box.classList.toggle("hide") === false;
      add.setAttribute("aria-expanded", open);
    });
  }

  const panel = document.getElementById("lib-run");
  const runId = panel && panel.dataset.run;
  if (runId) {
    const text = document.getElementById("lib-run-text");
    const bar = document.getElementById("lib-run-bar");
    panel.classList.remove("hide");
    window.Rulebook.follow(runId, {
      status: (d) => { text.textContent = d.text || ""; },
      progress: (d) => {
        if (d.total) bar.style.width = `${Math.round((100 * d.done) / d.total)}%`;
        if (d.text) text.textContent = `${d.done + 1}/${d.total} · ${d.text}`;
      },
      done: (d) => {
        const q = new URLSearchParams({ msg: "done" });
        if (d.failed && d.failed.length) q.set("failed", d.failed.join("|"));
        if (d.empty && d.empty.length) q.set("empty", d.empty.join("|"));
        location.replace(`/library?${q}`);
      },
      end: () => { location.replace("/library?msg=done"); },
      error: (d) => {
        panel.querySelector(".spin")?.remove();
        panel.classList.add("flash", "err");
        text.textContent = d.text || "";
      },
    });
  }
}
