// The card ellipsis opens the actions for that video. Each one is a real form, so the page works without this script.
(function () {
  const menu = document.createElement("div");
  menu.className = "card-popover";
  menu.hidden = true;
  menu.setAttribute("role", "menu");
  const dialog = document.createElement("dialog");
  dialog.className = "picker-dialog";
  const toast = document.createElement("p");
  toast.className = "toast";
  toast.hidden = true;
  // Screen readers announce each message without moving focus.
  toast.setAttribute("role", "status");
  toast.setAttribute("aria-live", "polite");
  document.body.append(menu, dialog, toast);

  let timer = 0;
  let posting = false;
  // The ⋮ that opened the menu: the menu lives at the end of <body>, so its forms find their card through it.
  let menuOpener = null;

  function isFragment(html) {
    return !/<(?:!doctype|html|head|body|link)\b/i.test(html);
  }

  function closeMenu() {
    menu.hidden = true;
    menu.replaceChildren();
  }
  // Back from a page a menu item led to shouldn't find the menu still open.
  window.addEventListener("pagehide", () => {
    closeMenu();
    if (dialog.open) dialog.close();
  });

  // A toast stays for TOAST_MS, counted again from each new message, and waits while the pointer is on it.
  const TOAST_MS = 3000;
  const TOAST_FADE_MS = 200;
  let toastTimer = 0;

  function hideToastSoon(delay) {
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toast.classList.add("leaving");
      toastTimer = window.setTimeout(() => {
        toast.hidden = true;
        toast.classList.remove("leaving");
      }, TOAST_FADE_MS);
    }, delay);
  }

  function showToast(message) {
    toast.textContent = message;
    toast.classList.remove("leaving");
    toast.hidden = false;
    hideToastSoon(TOAST_MS);
  }

  toast.addEventListener("mouseenter", () => {
    window.clearTimeout(toastTimer);
    toast.classList.remove("leaving");
  });
  toast.addEventListener("mouseleave", () => hideToastSoon(TOAST_MS / 2));

  function syncButton(form) {
    const button = form.querySelector("[data-picker-submit]");
    const results = form.querySelector("[data-picker-results]");
    const hint = form.querySelector("[data-picker-hint]");
    if (!button || !results) return;
    const selected = form.querySelector('[name="collection_id"]:checked');
    const name = form.querySelector('[name="q"]').value.trim();
    const exact = results.dataset.exact === "1";
    const creating = name !== "" && !selected && !exact;
    button.disabled = !selected && !creating;
    button.textContent = creating ? "Create" : "Add";
    if (hint) hint.hidden = Boolean(selected) || creating;
  }

  async function loadForm(url) {
    const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" } });
    const html = (await response.text()).trim();
    if (!response.ok || response.redirected || !html || !isFragment(html)) {
      window.location = url;
      return null;
    }
    return html;
  }

  async function openPicker(url) {
    closeMenu();
    const html = await loadForm(url);
    if (!html) return;
    dialog.innerHTML = html;
    if (!dialog.open) dialog.showModal();
    const box = dialog.querySelector('[name="q"]');
    if (box) box.focus();
    syncButton(dialog.querySelector("form"));
  }

  async function refresh(form, url) {
    const box = form.querySelector('[name="q"]');
    const next = new URL(url || form.dataset.url, window.location.origin);
    next.searchParams.set("q", box.value);
    const html = await loadForm(next);
    if (!html) return;
    const holder = document.createElement("template");
    holder.innerHTML = html;
    const fresh = holder.content.querySelector("form");
    const results = fresh.querySelector("[data-picker-results]");
    const current = form.querySelector("[data-picker-results]");
    if (results && current) current.replaceWith(results);
    const sides = fresh.querySelector("[data-picker-sides]");
    const currentSides = form.querySelector("[data-picker-sides]");
    if (sides && currentSides) currentSides.replaceWith(sides);
    form.querySelector('[name="side"]').value = fresh.querySelector('[name="side"]').value;
    form.dataset.url = fresh.dataset.url;
    syncButton(form);
  }

  function placeMenu(opener) {
    const rect = opener.getBoundingClientRect();
    menu.style.top = `${Math.max(8, rect.top - menu.offsetHeight - 4)}px`;
    menu.style.left = `${Math.max(8, rect.right - menu.offsetWidth)}px`;
  }

  async function openMenu(opener) {
    if (!menu.hidden && menu.dataset.for === opener.href) {
      closeMenu();
      return;
    }
    const html = await loadForm(opener.href);
    if (!html) return;
    menu.innerHTML = html;
    menu.hidden = false;
    menu.dataset.for = opener.href;
    menuOpener = opener;
    placeMenu(opener);
  }

  // A page brought back by Back or Forward (the browser's page cache) shows My List as it was when it was left.
  // When My List changed since, on another page, the page is read again so its buttons and rows are current.
  const CHANGED = "sanjuro.myListChanged";
  let seenAt = Date.now();
  function noteChange() {
    seenAt = Date.now();
    try {
      localStorage.setItem(CHANGED, String(seenAt));
    } catch (_error) {
      // Storage refused (private mode): a page from the cache may show the old state until it's reloaded.
    }
  }
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    let changedAt = 0;
    try {
      changedAt = Number(localStorage.getItem(CHANGED)) || 0;
    } catch (_error) {
      changedAt = 0;
    }
    if (changedAt > seenAt) location.reload();
  });

  // Every My List button for this video or series on the page shows the new state.
  function setSaved(attribute, id, saved) {
    document.querySelectorAll(`[data-my-list][data-${attribute}="${id}"]`).forEach((form) => {
      const button = form.querySelector("button");
      if (!button) return;
      button.setAttribute("aria-pressed", saved ? "true" : "false");
      // Labelled buttons always say "My List": + or ✓ shows the state, and the button keeps its width.
      if (button.hasAttribute("aria-label")) button.setAttribute("aria-label", saved ? "Remove from My List" : "Add to My List");
    });
    // An episode's menu shows ✓ while either the episode or its series is saved.
    document.querySelectorAll("[data-my-list-menu]").forEach((menu) => {
      const on = Boolean(menu.querySelector('[data-my-list] [aria-pressed="true"]'));
      const summary = menu.querySelector("summary");
      summary.toggleAttribute("data-on", on);
    });
  }

  // My List rows (Home's row, the My List page) follow every + on the page: a save puts its card first,
  // taking one out removes it, and a row that empties folds away. Cards around them slide into place.
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const EASE = "cubic-bezier(0.2, 0.7, 0.3, 1)";

  function slide(row, change) {
    const cards = [...row.children];
    const before = new Map(cards.map((card) => [card, card.getBoundingClientRect()]));
    change();
    if (reduceMotion.matches) return;
    for (const [card, was] of before) {
      if (!card.isConnected) continue;
      const now = card.getBoundingClientRect();
      const dx = was.left - now.left;
      const dy = was.top - now.top;
      if (Math.abs(dx) < 1 && Math.abs(dy) < 1) continue;
      card.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], { duration: 260, easing: EASE });
    }
  }

  function fold(element, open) {
    if (reduceMotion.matches) {
      element.hidden = !open;
      return;
    }
    element.hidden = false;
    const height = `${element.scrollHeight}px`;
    element.style.overflow = "hidden";
    const frames = open
      ? [{ height: "0px", opacity: 0 }, { height, opacity: 1 }]
      : [{ height, opacity: 1 }, { height: "0px", opacity: 0, marginTop: "0px", marginBottom: "0px" }];
    element.animate(frames, { duration: 280, easing: EASE }).finished.then(() => {
      element.style.overflow = "";
      element.hidden = !open;
    });
  }

  function fits(show, kind) {
    if (show === "movies") return kind === "video";
    if (show === "series") return kind === "series" || kind === "episode";
    return true;
  }

  function rowEmptied(row, empty) {
    const section = row.closest("[data-my-list-section]");
    if (section && section.hidden !== empty) fold(section, !empty);
    const note = row.parentElement.querySelector("[data-my-list-empty]");
    if (note) note.hidden = !empty;
  }

  function followMyList(data) {
    const key = data.video_id
      ? `video:${data.video_id}`
      : data.collection_id
        ? `collection:${data.collection_id}`
        : `series:${data.series_id}`;
    document.querySelectorAll("[data-my-list-row]").forEach((row) => {
      const present = row.querySelector(`:scope > [data-entry="${key}"]`);
      if (!data.saved) {
        if (!present) return;
        const out = reduceMotion.matches
          ? Promise.resolve()
          : present.animate([{ opacity: 1, transform: "scale(1)" }, { opacity: 0, transform: "scale(0.92)" }], { duration: 180, easing: "ease-in" }).finished;
        out.then(() => {
          slide(row, () => present.remove());
          if (!row.children.length) rowEmptied(row, true);
        });
        return;
      }
      if (present || !data.card || !fits(row.dataset.show, data.kind)) return;
      const holder = document.createElement("template");
      holder.innerHTML = data.card;
      const card = holder.content.querySelector("li");
      if (!card) return;
      const wasEmpty = !row.children.length;
      slide(row, () => {
        row.prepend(card);
        const limit = Number(row.dataset.limit || 0);
        while (limit && row.children.length > limit) row.lastElementChild.remove();
      });
      if (wasEmpty) rowEmptied(row, false);
      if (!reduceMotion.matches) {
        card.animate([{ opacity: 0, transform: "scale(0.92)" }, { opacity: 1, transform: "scale(1)" }], { duration: 260, easing: EASE });
      }
    });
  }

  // A removed card folds away; an emptied day (Watch history) or row goes with it.
  function removeCard(card) {
    const list = card.parentElement;
    const done = () => {
      card.remove();
      if (list && !list.children.length) {
        const holder = list.closest(".hist-day, section.shelf");
        if (holder) holder.remove();
      }
    };
    if (reduceMotion.matches) {
      done();
      return;
    }
    card.style.overflow = "hidden";
    card.animate(
      [{ opacity: 1, maxHeight: `${card.offsetHeight}px` }, { opacity: 0, maxHeight: `${card.offsetHeight}px` }],
      { duration: 200, easing: "ease-in" },
    ).finished.then(done, done);
  }

  function leave(form) {
    const next = form.querySelector('[name="next"]');
    window.location = next && next.value ? next.value : window.location.href;
  }

  document.addEventListener("click", (event) => {
    const add = event.target.closest("[data-collection-add]");
    if (add) {
      event.preventDefault();
      openPicker(add.href);
      return;
    }
    const opener = event.target.closest("[data-collection-menu]");
    if (opener) {
      event.preventDefault();
      openMenu(opener);
      return;
    }
    const cancel = event.target.closest("[data-picker-cancel]");
    if (cancel && dialog.open) {
      event.preventDefault();
      dialog.close();
      return;
    }
    const side = event.target.closest("[data-picker-side]");
    if (side && dialog.open) {
      event.preventDefault();
      const form = dialog.querySelector("form");
      refresh(form, side.href);
      return;
    }
    if (!menu.hidden && !event.target.closest(".card-popover")) closeMenu();
    document.querySelectorAll("[data-my-list-menu][open]").forEach((open) => {
      if (!open.contains(event.target)) open.open = false;
    });
  });

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (posting || !form.matches("[data-my-list], [data-effect]")) return;
    event.preventDefault();
    // A choice in an episode's My List menu closes the menu straight away; the toast says what happened.
    const listMenu = form.closest("[data-my-list-menu]");
    if (listMenu) listMenu.open = false;
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { Accept: "application/json", "X-Fragment": "1" },
    });
    if (response.redirected || !response.ok) {
      posting = true;
      form.submit();
      return;
    }
    let data = {};
    try {
      data = await response.json();
    } catch (_error) {
      data = {};
    }
    closeMenu();
    if (data.message) showToast(data.message);
    if (form.matches("[data-my-list]")) {
      noteChange();
      if (data.video_id) setSaved("video", data.video_id, data.saved);
      if (data.series_id) setSaved("series", data.series_id, data.saved);
      if (data.collection_id) setSaved("collection", data.collection_id, data.saved);
      followMyList(data);
      return;
    }
    if (form.dataset.effect === "remove") {
      const owner = menu.contains(form) && menuOpener ? menuOpener : form;
      const card = owner.closest(".card");
      if (card) removeCard(card);
      else leave(form);
    }
  });

  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });

  dialog.addEventListener("input", (event) => {
    if (event.target.name !== "q") return;
    const form = event.target.form;
    const error = form.querySelector("[data-picker-error]");
    if (error) error.hidden = true;
    window.clearTimeout(timer);
    timer = window.setTimeout(() => refresh(form), 200);
  });

  dialog.addEventListener("change", (event) => {
    if (event.target.name === "collection_id") syncButton(event.target.form);
  });

  dialog.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target;
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { Accept: "application/json", "X-Fragment": "1" },
    });
    let data = {};
    try {
      data = await response.json();
    } catch (_error) {
      data = {};
    }
    if (!response.ok) {
      const error = form.querySelector("[data-picker-error]");
      if (error) {
        error.textContent = data.error || "Could not add that.";
        error.hidden = false;
      }
      return;
    }
    dialog.close();
    showToast(data.message || "Added.");
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    closeMenu();
    document.querySelectorAll("[data-my-list-menu][open]").forEach((open) => {
      open.open = false;
    });
  });
})();
