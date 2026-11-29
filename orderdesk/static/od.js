// Keep the Listen badge current, and reload a waiting page when the machine finishes a step.
(function () {
  const badge = document.getElementById("listen-badge");
  const watch = document.body.dataset.watch === "1";
  let last = null;
  async function poll() {
    try {
      const r = await fetch("/api/status", { cache: "no-store" });
      const s = await r.json();
      if (badge) {
        badge.textContent = s.open_tickets;
        badge.classList.toggle("zero", s.open_tickets === 0);
      }
      const sig = s.open_tickets + ":" + s.jobs.map(j => j.id + j.status).join(",");
      if (watch && last !== null && sig !== last) location.reload();
      last = sig;
    } catch (e) { /* the app may be restarting */ }
  }
  poll();
  setInterval(poll, 2500);
})();
