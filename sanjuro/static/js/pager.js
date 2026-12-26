// Load the next page when its Next link scrolls into view. The link stays, and
// still opens that page on its own. A grid or table body (`data-page-grid`) takes the page's items (its
// cards or rows); a list by day (`data-page-days`, Watch history) takes its day sections, and a day already
// shown takes that day's rows. Each load sends `pager:append` to the grid, with the new items and `done`
// once there are no more pages, so a page's own script can take them in (collection-edit.js).
(function () {
  const pager = document.querySelector("[data-auto-page]");
  const link = pager && pager.querySelector("[data-next]");
  const grid = document.querySelector("[data-page-grid], [data-page-days]");
  if (!pager || !link || !grid || !("IntersectionObserver" in window)) return;

  let loading = false;

  function isFragment(html) {
    return !/<(?:!doctype|html|head|body|link)\b/i.test(html);
  }

  function stillVisible() {
    return link.isConnected && link.getBoundingClientRect().top <= window.innerHeight;
  }

  function finish() {
    link.remove();
    if (!pager.querySelector("a")) pager.remove();
  }

  function announce(items, done) {
    grid.dispatchEvent(new CustomEvent("pager:append", { detail: { items, done } }));
  }

  async function load() {
    if (loading || !link.isConnected || !stillVisible()) return;
    loading = true;
    try {
      const response = await fetch(link.href, { headers: { Accept: "text/html", "X-Fragment": "1" } });
      const html = (await response.text()).trim();
      if (!response.ok || response.redirected || !html || !isFragment(html)) return;
      const holder = document.createElement("template");
      holder.innerHTML = html;
      let items;
      if (grid.matches("[data-page-days]")) {
        items = [...holder.content.querySelectorAll("[data-day]")];
        for (const day of items) {
          const last = grid.querySelector(":scope > [data-day]:last-of-type");
          if (last && last.dataset.day === day.dataset.day) {
            last.querySelector("ul").append(...day.querySelectorAll("li"));
          } else {
            grid.appendChild(day);
          }
        }
      } else {
        items = [...holder.content.children];
        grid.append(...items);
      }
      if (!items.length) {
        finish();
        announce([], true);
        return;
      }
      const cursor = response.headers.get("X-Next-Cursor");
      announce(items, !cursor);
      if (!cursor) {
        finish();
        return;
      }
      const url = new URL(link.href, window.location.origin);
      url.searchParams.set("after", cursor);
      url.searchParams.delete("before");
      link.href = url.pathname + url.search;
    } catch {
      return;
    } finally {
      loading = false;
    }
    if (stillVisible()) load();
  }

  const observer = new IntersectionObserver((entries) => {
    if (entries.some((entry) => entry.isIntersecting)) load();
  });
  observer.observe(link);
})();
