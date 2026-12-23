// Dossier page: follow the analysis run (progress bar, status line) and reload when it ends.
{
  const data = document.getElementById("run-data");
  if (data && window.Rulebook) {
    const { run, back, failed } = JSON.parse(data.textContent);
    const text = document.getElementById("rtext");
    const bar = document.getElementById("rbar");
    const count = document.getElementById("rcount");
    const reload = () => location.replace(back);
    Rulebook.follow(run, {
      status: (d) => { text.textContent = d.text; },
      progress: (d) => {
        text.textContent = d.text;
        if (d.total) bar.style.width = `${Math.max(3, Math.round((100 * d.done) / d.total))}%`;
      },
      decision: (d) => { count.textContent = d.title; },
      done: reload,
      end: reload,
      error: (d) => { text.textContent = `${failed} ${d.text || ""}`; },
    });
  }
}

// Review list: filter chips (all / to review / needs action / complies / not relevant).
{
  const review = document.querySelector(".review");
  const apply = () => {
    if (!review) return;
    const f = review.dataset.filter;
    review.querySelectorAll(".rdoc").forEach((doc) => {
      const match = f === "all" || doc.querySelector(`.rsec.st-${f}`);
      doc.classList.toggle("nomatch", !match);
      if (f !== "all" && match) doc.open = true;
    });
  };
  if (review) {
    review.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        review.dataset.filter = chip.dataset.f;
        review.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
        apply();
      });
    });
    document.body.addEventListener("htmx:afterSettle", () => { apply(); counts(); });
  }
  // Chip counts follow the marks (the server sends each document's card only).
  function counts() {
    review.querySelectorAll(".chip").forEach((chip) => {
      const b = chip.querySelector("b");
      if (b) b.textContent = review.querySelectorAll(`.rsec.st-${chip.dataset.f}`).length;
    });
  }
}

// After a check (or a link to one regulation), bring its card into view.
// The browser would otherwise restore the old scroll position after a reload.
const focused = document.querySelector(".rdoc[data-focus]");
if (focused) {
  history.scrollRestoration = "manual";
  focused.scrollIntoView({ block: "start" });
}
