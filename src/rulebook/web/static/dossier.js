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
