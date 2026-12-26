// A series or set page: its menus (⋯ and a series' season picker), changing season in place, and the next
// episodes or entries as the list scrolls into view. Without this script the season links load the page for that
// season.
(function () {
  // A menu closes on a click elsewhere or Escape. ⋯ is a sheet on a phone, drawn by the menu itself (::before),
  // so a tap on the dimmed page lands on the menu element: that closes it too.
  for (const menu of document.querySelectorAll("[data-frame-menu], [data-season-menu]")) {
    document.addEventListener("click", (event) => {
      if (menu.open && (!menu.contains(event.target) || event.target === menu)) menu.open = false;
    });
    menu.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && menu.open) {
        menu.open = false;
        menu.querySelector("summary").focus();
      }
    });
  }

  const list = document.querySelector("[data-episodes]");
  if (!list) return;
  let cursor = list.dataset.cursor || "";
  let loading = false;
  let generation = 0;

  async function fetchItems(url) {
    const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" }, credentials: "same-origin" });
    if (!response.ok) throw new Error(`${response.status}`);
    return { html: await response.text(), next: response.headers.get("X-Next-Cursor") || "" };
  }

  // The next 25, when the end of the list comes near. The list's own `data-more` names the season.
  async function more() {
    if (loading || !cursor) return;
    loading = true;
    const asked = generation;
    try {
      const url = new URL(list.dataset.more, location.href);
      url.searchParams.set("after", cursor);
      // A set's list numbers its entries: say how many it already shows, so the numbers run on.
      url.searchParams.set("start", String(list.children.length));
      const found = await fetchItems(url);
      if (asked !== generation) return;
      list.insertAdjacentHTML("beforeend", found.html);
      cursor = found.next;
      watchEnd();
    } catch (error) {
      cursor = "";
    } finally {
      loading = false;
    }
  }

  const observer = "IntersectionObserver" in window
    ? new IntersectionObserver((entries) => {
        if (entries.some((entry) => entry.isIntersecting)) more();
      }, { rootMargin: "400px 0px" })
    : null;

  function watchEnd() {
    if (!observer) return;
    observer.disconnect();
    if (cursor && list.lastElementChild) observer.observe(list.lastElementChild);
  }
  watchEnd();

  // Another season: its first 25 in place of these, the address updated so Back and reload keep it.
  const picker = document.querySelector("[data-season-menu]");
  if (!picker) return;
  const label = picker.querySelector("[data-season-label]");
  picker.addEventListener("click", async (event) => {
    const link = event.target.closest("a[data-season]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    picker.open = false;
    if (link.getAttribute("aria-current") === "true") return;
    generation += 1;
    const asked = generation;
    list.classList.add("swapping");
    try {
      const found = await fetchItems(link.href);
      if (asked !== generation) return;
      list.innerHTML = found.html;
      cursor = found.next;
      const moreUrl = new URL(list.dataset.more, location.href);
      moreUrl.searchParams.set("season", link.dataset.season);
      list.dataset.more = moreUrl.pathname + moreUrl.search;
      for (const other of picker.querySelectorAll("a[data-season]")) other.removeAttribute("aria-current");
      link.setAttribute("aria-current", "true");
      label.textContent = link.textContent;
      history.replaceState(history.state, "", link.href);
      watchEnd();
    } catch (error) {
      location.href = link.href;
    } finally {
      if (asked === generation) list.classList.remove("swapping");
    }
  });
})();
