// A background queue's page (`templates/queues/page.html`, the same for every queue), and a queue's panel on the
// Overview. While the work runs or waits, refresh the status and the now-working block (or the panel) every 5
// seconds, just those, not the page; the block grows in and out (CSS). The server says which states change by
// themselves (`data-live`); off, unavailable and the like wait for a reload.
// Move to front happens in place: the row slides to the top and the rows it passes slide down, unless motion is
// reduced. Without this script the pages work with plain forms and reloads.
(function () {
  const POLL_MS = 5000;
  const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const live = document.querySelector("[data-queue-live]");
  if (live) {
    let busy = false;
    setInterval(async () => {
      if (busy || document.hidden) return;
      const current = document.querySelector("[data-queue-live]");
      if (current.dataset.live !== "true") return;
      busy = true;
      try {
        const response = await fetch(current.dataset.src, { headers: { Accept: "text/html", "X-Fragment": "1" } });
        if (!response.ok || response.redirected) return;
        const holder = document.createElement("template");
        holder.innerHTML = (await response.text()).trim();
        const next = holder.content.querySelector("[data-queue-live]");
        if (!next) return;
        current.dataset.state = next.dataset.state;
        current.dataset.live = next.dataset.live;
        current.querySelector(".adm-status").replaceWith(next.querySelector(".adm-status"));
        // The block keeps its wrapper, so opening and closing animate; closing keeps the old content until it's shut.
        const wrap = current.querySelector("[data-queue-now]");
        const nextWrap = next.querySelector("[data-queue-now]");
        const opening = nextWrap.dataset.open === "true";
        if (opening) wrap.querySelector(".cap-now-in").replaceWith(nextWrap.querySelector(".cap-now-in"));
        wrap.dataset.open = opening ? "true" : "false";
      } catch (_error) {
        // Try again next time.
      } finally {
        busy = false;
      }
    }, POLL_MS);
  }

  // A queue's panel on the Overview: the same refresh, replacing the whole panel (there may be several).
  document.querySelectorAll("[data-queue-panel]").forEach((first) => {
    const src = first.dataset.src;
    let busy = false;
    setInterval(async () => {
      const panel = document.querySelector(`[data-queue-panel][data-src="${src}"]`);
      if (busy || document.hidden || !panel || panel.dataset.live !== "true") return;
      busy = true;
      try {
        const response = await fetch(panel.dataset.src, { headers: { Accept: "text/html", "X-Fragment": "1" } });
        if (!response.ok || response.redirected || response.status === 204) return;
        const holder = document.createElement("template");
        holder.innerHTML = (await response.text()).trim();
        const next = holder.content.querySelector("[data-queue-panel]");
        if (next) panel.replaceWith(next);
      } catch (_error) {
        // Try again next time.
      } finally {
        busy = false;
      }
    }, POLL_MS);
  });

  const list = document.querySelector("[data-queue-rows]");
  if (!list) return;
  list.addEventListener("submit", async (event) => {
    const form = event.target.closest("[data-queue-front]");
    // Further pages post as a plain form: the video goes to the front, on the first page.
    if (!form || Number(list.getAttribute("start") || 1) !== 1) return;
    event.preventDefault();
    const row = form.closest("[data-queue-row]");
    const button = form.querySelector("button");
    button.disabled = true;
    let ok = false;
    try {
      const response = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Requested-With": "fetch" } });
      ok = response.ok;
    } catch (_error) {
      ok = false;
    }
    if (!ok) {
      form.submit();
      return;
    }
    const rows = [...list.querySelectorAll("[data-queue-row]")];
    const before = new Map(rows.map((r) => [r, r.getBoundingClientRect().top]));
    list.prepend(row);
    const reason = row.querySelector("[data-queue-reason]");
    reason.textContent = "Moved to front";
    reason.className = "cap-reason t-moved";
    const start = Number(list.getAttribute("start") || 1);
    [...list.querySelectorAll("[data-queue-row]")].forEach((r, i) => {
      r.querySelector("[data-queue-n]").textContent = String(start + i);
      r.querySelector("[data-queue-front]").hidden = start + i === 1;
    });
    button.disabled = false;
    if (reduced()) return;
    // FLIP: start each row where it was, then let it slide to where it is now.
    for (const r of rows) {
      const shift = before.get(r) - r.getBoundingClientRect().top;
      if (!shift) continue;
      r.classList.toggle("is-moving", r === row);
      r.animate([{ transform: `translateY(${shift}px)` }, { transform: "translateY(0)" }], {
        duration: r === row ? 360 : 300,
        easing: "cubic-bezier(.2,.7,.2,1)",
      }).finished.then(() => r.classList.remove("is-moving"), () => {});
    }
  });
})();
