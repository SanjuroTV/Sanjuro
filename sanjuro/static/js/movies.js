// Feature carousel and the sideways rows on the movies and series pages.
(function () {
  const ADVANCE_MS = 6000;
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");

  function scrollBehavior() {
    return motion.matches ? "auto" : "smooth";
  }

  const feature = document.querySelector("[data-feature]");
  if (feature) {
    const slides = [...feature.querySelectorAll("[data-slide]")];
    const crumbs = [...feature.querySelectorAll("[data-crumb]")];
    const trail = feature.querySelector("[data-trail]");
    let index = 0;
    let timer = null;
    feature.style.setProperty("--advance", `${ADVANCE_MS}ms`);

    // The current crumb's fill runs while autoplay does; starting it again restarts the fill.
    function restartFill() {
      feature.classList.remove("playing");
      void feature.offsetWidth;
      feature.classList.toggle("playing", timer !== null);
    }

    function show(next) {
      index = ((next % slides.length) + slides.length) % slides.length;
      slides.forEach((slide, i) => {
        slide.hidden = i !== index;
      });
      crumbs.forEach((crumb, i) => crumb.setAttribute("aria-selected", String(i === index)));
    }

    function stop() {
      if (timer !== null) window.clearInterval(timer);
      timer = null;
      feature.classList.add("paused");
    }

    function start() {
      stop();
      feature.classList.remove("paused");
      if (motion.matches || slides.length < 2 || document.hidden) {
        restartFill();
        return;
      }
      timer = window.setInterval(() => {
        show(index + 1);
        restartFill();
      }, ADVANCE_MS);
      restartFill();
    }

    if (slides.length > 1 && trail) {
      trail.hidden = false;
      crumbs.forEach((crumb, i) => {
        crumb.addEventListener("click", () => {
          show(i);
          start();
        });
      });
      // Arrow keys step through the slides; focus stays on what had it (a crumb, or the slide's link).
      feature.addEventListener("keydown", (event) => {
        if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
        event.preventDefault();
        const onSlide = slides.includes(document.activeElement);
        const onCrumb = crumbs.includes(document.activeElement);
        show(index + (event.key === "ArrowRight" ? 1 : -1));
        if (onSlide) slides[index].focus();
        if (onCrumb) crumbs[index].focus();
        start();
      });
      // A sideways swipe on a touch screen changes slides; a tap still opens one.
      let touchX = null;
      feature.addEventListener("touchstart", (event) => {
        touchX = event.touches.length === 1 ? event.touches[0].clientX : null;
      }, { passive: true });
      feature.addEventListener("touchend", (event) => {
        if (touchX === null) return;
        const dx = event.changedTouches[0].clientX - touchX;
        touchX = null;
        if (Math.abs(dx) < 40) return;
        show(index + (dx < 0 ? 1 : -1));
        start();
      });
      feature.addEventListener("mouseenter", stop);
      feature.addEventListener("mouseleave", start);
      feature.addEventListener("focusin", stop);
      feature.addEventListener("focusout", (event) => {
        if (!feature.contains(event.relatedTarget)) start();
      });
      document.addEventListener("visibilitychange", () => (document.hidden ? stop() : start()));
      motion.addEventListener("change", start);
      show(0);
      start();
    }
  }

  function isFragment(html) {
    return !/<(?:!doctype|html|head|body|link)\b/i.test(html);
  }

  function bindScroller(scroller) {
    if (scroller.dataset.bound) return;
    const row = scroller.querySelector("[data-row]");
    const prev = scroller.querySelector("[data-prev]");
    const next = scroller.querySelector("[data-next]");
    if (!row || !prev || !next) return;
    scroller.dataset.bound = "1";

    let cursor = row.dataset.cursor || "";
    let loading = false;

    function atEnd() {
      const max = row.scrollWidth - row.clientWidth;
      return max <= 4 || row.scrollLeft >= max - 4;
    }

    function update() {
      const max = row.scrollWidth - row.clientWidth;
      const overflow = max > 4;
      prev.hidden = !overflow || row.scrollLeft <= 4;
      next.hidden = !(overflow && row.scrollLeft < max - 4) && !cursor;
    }

    function step() {
      return Math.max(row.clientWidth * 0.85, 220);
    }

    function append(html) {
      const holder = document.createElement("template");
      holder.innerHTML = html.trim();
      const items = [...holder.content.querySelectorAll("li")];
      items.forEach((item) => row.appendChild(item));
      return items.length;
    }

    async function loadMore() {
      if (!cursor || loading || !row.dataset.more) return 0;
      loading = true;
      const url = new URL(row.dataset.more, window.location.origin);
      url.searchParams.set("after", cursor);
      try {
        const response = await fetch(url, { headers: { Accept: "text/html" } });
        const html = await response.text();
        if (!response.ok || response.redirected || !isFragment(html)) {
          cursor = "";
          return 0;
        }
        const count = append(html);
        cursor = count ? response.headers.get("X-Next-Cursor") || "" : "";
        if (!cursor) delete row.dataset.cursor;
        else row.dataset.cursor = cursor;
        return count;
      } catch {
        return 0;
      } finally {
        loading = false;
        update();
      }
    }

    // How many cards sit fully inside the row. One more than this can scroll.
    function cardsThatFit() {
      const width = row.clientWidth;
      const card = row.querySelector(":scope > li");
      if (!card || width <= 0) return null;
      const cardWidth = card.getBoundingClientRect().width;
      if (cardWidth <= 0) return null;
      const gap = parseFloat(getComputedStyle(row).columnGap) || 0;
      return Math.floor((width + gap) / (cardWidth + gap));
    }

    // A row that fits on screen never scrolls, so keep one item past the edge
    // while another page exists. Further pages still load as that item scrolls in.
    let chain = Promise.resolve();

    function fillToScroll() {
      chain = chain
        .then(async () => {
          let fit = cardsThatFit();
          while (cursor && fit !== null && row.childElementCount <= fit) {
            const count = await loadMore();
            if (!count) break;
            fit = cardsThatFit();
          }
        })
        .catch(() => {});
    }

    prev.addEventListener("click", () => row.scrollBy({ left: -step(), behavior: scrollBehavior() }));
    next.addEventListener("click", async () => {
      if (!atEnd()) {
        row.scrollBy({ left: step(), behavior: scrollBehavior() });
        return;
      }
      const before = row.scrollWidth;
      if (await loadMore()) {
        row.scrollTo({ left: before, behavior: scrollBehavior() });
      }
    });
    row.addEventListener(
      "scroll",
      () => {
        update();
        if (atEnd()) loadMore();
      },
      { passive: true },
    );
    window.addEventListener("resize", () => {
      update();
      fillToScroll();
    });
    update();
    fillToScroll();
  }

  document.querySelectorAll("[data-scroller]").forEach(bindScroller);

  // Sets strips (Browse → Videos, Home's Videos row): their cards take the width of the grid's columns below,
  // so a set is the same size as the videos under it. The stylesheet only uses it on tablets and desktops.
  if ("ResizeObserver" in window) {
    for (const strip of document.querySelectorAll(".sets-strip")) {
      const grid = strip.closest("section")?.querySelector(":scope > .grid") || document.querySelector("[data-page-grid]");
      if (!grid) continue;
      new ResizeObserver(() => {
        const card = grid.querySelector(":scope > .card");
        if (card) strip.style.setProperty("--card-w", `${card.getBoundingClientRect().width}px`);
      }).observe(grid);
    }
  }

  const further = document.querySelector("[data-shelf-more]");
  if (further) {
    let cursor = further.dataset.cursor || "";
    let loading = false;

    async function loadShelves() {
      if (!cursor || loading) return;
      const rect = further.getBoundingClientRect();
      if (rect.top > window.innerHeight + 400) return;
      loading = true;
      const url = new URL(further.dataset.url, window.location.origin);
      url.searchParams.set("after", cursor);
      url.searchParams.set("start", String(document.querySelectorAll(".shelf").length));
      try {
        const response = await fetch(url, { headers: { Accept: "text/html" } });
        const html = (await response.text()).trim();
        if (!response.ok || response.redirected || !html || !isFragment(html)) {
          cursor = "";
          further.remove();
          return;
        }
        further.insertAdjacentHTML("beforebegin", html);
        further.parentElement.querySelectorAll("[data-scroller]").forEach(bindScroller);
        cursor = html ? response.headers.get("X-Next-Cursor") || "" : "";
        if (!cursor) further.remove();
        else further.dataset.cursor = cursor;
      } catch {
        cursor = "";
        further.remove();
      } finally {
        loading = false;
      }
      if (cursor && further.isConnected) loadShelves();
    }

    window.addEventListener("scroll", loadShelves, { passive: true });
    loadShelves();
  }
})();
