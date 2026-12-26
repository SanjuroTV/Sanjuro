// Needs review, without reloading the page:
// - Show more at the foot of a section's list fetches the section's next rows and puts them, with the next Show
//   more, in its place. Without this script it opens the page from the next group on.
// - Apply, Ignore and Mark reviewed post in the background; the row then folds away and the section's counts
//   go down by one. A refusal (no choice made, say) shows under the row's buttons. Without this script each posts
//   and the page comes back.
(function () {
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");

  document.addEventListener("click", async (event) => {
    const link = event.target.closest("[data-rv-more]");
    if (!link) return;
    event.preventDefault();
    if (link.dataset.loading) return;
    link.dataset.loading = "1";
    const url = new URL(link.href);
    url.searchParams.set("part", link.dataset.rvMore);
    try {
      const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" } });
      const html = (await response.text()).trim();
      if (!response.ok || response.redirected || /<(?:!doctype|html|body)\b/i.test(html)) throw new Error("not rows");
      const holder = document.createElement("template");
      holder.innerHTML = html;
      holder.content.querySelectorAll("li").forEach((row) => row.classList.add("rv-new"));
      link.closest("li").replaceWith(holder.content);
    } catch (error) {
      window.location.href = link.href;
    }
  });

  // A number shown as "1,234"; "100+" (a capped count) stays as it is.
  function lessOne(element) {
    if (!element || /\+/.test(element.textContent)) return;
    const n = parseInt(element.textContent.replace(/[^\d]/g, ""), 10);
    if (!Number.isNaN(n) && n > 0) element.textContent = (n - 1).toLocaleString("en-US");
  }

  function countDown(list) {
    const section = list.closest("section");
    lessOne(document.querySelector(`.rv-jump a[href="#${section.id}"] span`));
    const more = list.querySelector("[data-rv-more]");
    if (!more) return;
    lessOne(more.querySelector("[data-rv-shown]"));
    lessOne(more.querySelector("[data-rv-total]"));
    // The next rows still start after the last one shown; only how many are shown changes.
    const url = new URL(more.href);
    const shown = parseInt(url.searchParams.get("shown") || "0", 10);
    if (shown > 0) url.searchParams.set("shown", String(shown - 1));
    more.href = url.toString();
  }

  // One at a time per list, so two rows settled in quick succession don't fetch the same next row.
  const queues = new WeakMap();

  // The section's next row takes the place of one just settled, with the next Show more after it; the list keeps
  // its length until the section runs out.
  function backfill(list) {
    const run = async () => {
      const more = list.querySelector("[data-rv-more]");
      if (!more) return;
      const url = new URL(more.href);
      url.searchParams.set("part", more.dataset.rvMore);
      url.searchParams.set("one", "1");
      try {
        const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" } });
        const html = (await response.text()).trim();
        if (!response.ok || response.redirected || /<(?:!doctype|html|body)\b/i.test(html)) return;
        const holder = document.createElement("template");
        holder.innerHTML = html;
        holder.content.querySelectorAll("li").forEach((row) => row.classList.add("rv-new"));
        more.closest("li").replaceWith(holder.content);
      } catch (error) {
        // Show more is still there; it'll carry on from the same place.
      }
    };
    const next = (queues.get(list) || Promise.resolve()).then(run);
    queues.set(list, next);
    return next;
  }

  function fold(row) {
    const list = row.parentElement;
    const gone = async () => {
      if (!row.isConnected) return;
      row.remove();
      await backfill(list);
      if (!list.querySelector("li")) {
        // Nothing left in the section, not even Show more: it goes, and its chip.
        const section = list.closest("section");
        document.querySelector(`.rv-jump a[href="#${section.id}"]`)?.remove();
        section.remove();
      }
    };
    countDown(list);
    if (still.matches) return gone();
    row.style.height = `${row.offsetHeight}px`;
    row.getBoundingClientRect(); // take the height before the change, so it animates
    row.classList.add("rv-leaving");
    row.style.height = "0px";
    row.addEventListener("transitionend", (event) => event.propertyName === "height" && gone());
    setTimeout(() => row.isConnected && gone(), 500);
  }

  document.addEventListener("submit", async (event) => {
    const form = event.target.closest("[data-rv-post]");
    if (!form) return;
    event.preventDefault();
    const row = form.closest("li");
    if (row.dataset.posting) return;
    row.dataset.posting = "1";
    const note = row.querySelector("[data-rv-error]");
    if (note) note.textContent = "";
    try {
      // `form.action` would be the submit buttons, which are named "action": read the attribute.
      const response = await fetch(form.getAttribute("action"), {
        method: "POST",
        body: new FormData(form, event.submitter || undefined),
        headers: { Accept: "application/json", "X-Fragment": "1" },
      });
      // Gone already (done in another tab): fold it away all the same.
      if (response.ok || response.status === 404) return fold(row);
      const answer = await response.json().catch(() => ({}));
      if (note) note.textContent = answer.message || "That didn’t work. Try again.";
    } catch (error) {
      if (note) note.textContent = "That didn’t work. Check the connection and try again.";
    } finally {
      delete row.dataset.posting;
    }
  });
})();
