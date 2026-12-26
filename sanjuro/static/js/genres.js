// Genre pickers and Library → Fields → Genres.
//
// - "More genres" ([data-gn-more]) loads the next page of chips in place (its data-src, with X-Fragment), and
//   moves on to the page after (X-Next-Cursor) or goes when there's none. The new chips open by animating
//   their height (CSS grid rows), unless reduced motion is asked for.
// - A row's Change link ([data-gn-toggle]) opens and closes its panel ([data-gn-panel], aria-controls) in place,
//   filling it from data-src the first time. Without JavaScript the links reload the page instead.
// - A button with data-confirm asks first.
(function () {
  function isFragment(html) {
    return !/<(?:!doctype|html|head|body|link)\b/i.test(html);
  }

  async function fetchFragment(url) {
    const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" } });
    const html = (await response.text()).trim();
    if (!response.ok || response.redirected || !isFragment(html)) return null;
    return { html, next: response.headers.get("X-Next-Cursor") };
  }

  function openSoon(box) {
    // Two frames, so the closed state is drawn first and the change animates.
    requestAnimationFrame(() => requestAnimationFrame(() => box.setAttribute("data-open", "true")));
  }

  async function more(link) {
    if (link.dataset.loading) return;
    link.dataset.loading = "1";
    try {
      const found = await fetchFragment(link.dataset.src);
      if (!found) {
        window.location.href = link.href;
        return;
      }
      const chips = link.closest(".gn-picker").querySelector("[data-gn-chips]");
      const box = document.createElement("div");
      box.className = "gn-grow";
      box.setAttribute("data-open", "false");
      const inner = document.createElement("div");
      inner.className = "gn-grow-in";
      inner.innerHTML = found.html;
      box.appendChild(inner);
      // Chips already shown (a chosen genre listed at the end) aren't added twice.
      const have = new Set([...chips.querySelectorAll("input")].map((input) => input.value));
      inner.querySelectorAll("label").forEach((label) => {
        if (have.has(label.querySelector("input").value)) label.remove();
      });
      chips.after(box);
      openSoon(box);
      if (found.next) {
        const url = new URL(link.dataset.src, window.location.href);
        url.searchParams.set("after", found.next);
        link.dataset.src = url.pathname + url.search;
      } else {
        link.remove();
      }
    } finally {
      delete link.dataset.loading;
    }
  }

  async function toggle(link) {
    const panel = document.getElementById(link.getAttribute("aria-controls"));
    if (!panel) return false;
    const opening = panel.getAttribute("data-open") !== "true";
    if (opening) {
      const inner = panel.querySelector(".gn-panel-in");
      if (!inner.children.length) {
        const found = await fetchFragment(panel.dataset.src);
        if (!found) return false;
        inner.innerHTML = found.html;
      }
      panel.removeAttribute("inert");
      openSoon(panel);
    } else {
      panel.setAttribute("data-open", "false");
      panel.setAttribute("inert", "");
    }
    link.setAttribute("aria-expanded", String(opening));
    link.textContent = opening ? "Close" : link.dataset.label;
    return true;
  }

  document.addEventListener("click", async (event) => {
    const moreLink = event.target.closest("[data-gn-more]");
    if (moreLink) {
      event.preventDefault();
      more(moreLink);
      return;
    }
    const toggleLink = event.target.closest("[data-gn-toggle]");
    if (toggleLink) {
      event.preventDefault();
      if (!(await toggle(toggleLink))) window.location.href = toggleLink.href;
      return;
    }
    const confirming = event.target.closest("button[data-confirm]");
    if (confirming && !window.confirm(confirming.dataset.confirm)) event.preventDefault();
  });
})();
