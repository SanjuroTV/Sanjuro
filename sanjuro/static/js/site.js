// Small things every signed-in page does: the account menu, the Library menu and More close on a click elsewhere
// or Escape (they're <details>, so they open without this script), the search box offers Browse while it's empty, and the viewer's
// time zone goes in a cookie, for every date and time the server shows (web/times.py). Menus close when the page is left, so Back doesn't find them open.
(function () {
  document.querySelectorAll("[data-account-menu], [data-lib-menu], [data-nav-more]").forEach((menu) => {
    document.addEventListener("click", (event) => {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && menu.open) {
        menu.open = false;
        menu.querySelector("summary").focus();
      }
    });
  });
  // The search box: while it's empty and focused it offers Browse (fetched once) and this device's recent
  // searches; typing hides that. Searches are remembered here, the last few, newest first.
  const search = document.querySelector("[data-search]");
  if (search) {
    const box = search.querySelector('input[name="q"]');
    const drop = search.querySelector("[data-search-drop]");
    const RECENT_KEY = "sanjuro.searches";
    const recent = () => {
      try {
        const list = JSON.parse(window.localStorage.getItem(RECENT_KEY) || "[]");
        return Array.isArray(list) ? list.filter((q) => typeof q === "string").slice(0, 5) : [];
      } catch (_error) {
        return [];
      }
    };
    const remember = (q) => {
      try {
        const list = [q, ...recent().filter((old) => old.toLowerCase() !== q.toLowerCase())].slice(0, 5);
        window.localStorage.setItem(RECENT_KEY, JSON.stringify(list));
      } catch (_error) {
        // Blocked storage: nothing remembered.
      }
    };
    const fillRecent = () => {
      const holder = drop.querySelector("[data-recent-searches]");
      const list = drop.querySelector("[data-recent-list]");
      if (!holder || !list) return;
      const items = recent();
      list.replaceChildren(
        ...items.map((q) => {
          const link = document.createElement("a");
          link.className = "sr-item";
          link.setAttribute("role", "option");
          link.href = `${search.dataset.searchUrl}?q=${encodeURIComponent(q)}`;
          link.innerHTML = '<span class="sr-ico"><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M5 12a7 7 0 1 0 2-4.9M5 4v3.5h3.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></span><span><b></b></span>';
          link.querySelector("b").textContent = q;
          return link;
        }),
      );
      holder.hidden = !items.length;
    };
    // Empty or one or two letters: Browse and recent searches. Three or more: suggestions, sorted into kinds,
    // for the latest letters only (an older answer that arrives late is dropped).
    let browseHtml = null;
    let timer = 0;
    let pending = null;
    let shownFor = null;
    const open = () => {
      if (document.activeElement !== box) return;
      drop.hidden = false;
      search.classList.add("open");
      box.setAttribute("aria-expanded", "true");
    };
    const hide = () => {
      drop.hidden = true;
      search.classList.remove("open");
      box.setAttribute("aria-expanded", "false");
      box.removeAttribute("aria-activedescendant");
    };
    const showBrowse = async () => {
      if (browseHtml === null) {
        try {
          const response = await fetch(search.dataset.browseUrl, { headers: { "X-Fragment": "1" } });
          if (!response.ok) return;
          browseHtml = await response.text();
        } catch (_error) {
          return;
        }
      }
      if (box.value.trim().length >= 3) return;
      drop.innerHTML = browseHtml;
      shownFor = "";
      fillRecent();
      open();
    };
    const showSuggestions = async (q) => {
      if (pending) pending.abort();
      pending = new AbortController();
      try {
        const url = `${search.dataset.suggestUrl}?q=${encodeURIComponent(q)}`;
        const response = await fetch(url, { headers: { "X-Fragment": "1" }, signal: pending.signal });
        if (!response.ok || box.value.trim() !== q) return;
        drop.innerHTML = await response.text();
        shownFor = q;
        open();
      } catch (_error) {
        // Aborted by newer letters, or offline: leave what's shown.
      }
    };
    const show = () => {
      const q = box.value.trim();
      window.clearTimeout(timer);
      if (q.length < 3) {
        if (pending) pending.abort();
        showBrowse();
      } else if (q !== shownFor) {
        timer = window.setTimeout(() => showSuggestions(q), 120);
      } else {
        open();
      }
    };
    // ↑ ↓ choose an entry, Enter opens it; with none chosen, Enter searches.
    const entries = () => [...drop.querySelectorAll("[data-ac-item], .sr-item")];
    const choose = (step) => {
      const list = entries();
      if (!list.length) return;
      const current = list.findIndex((item) => item.classList.contains("active"));
      const next = current < 0 ? (step > 0 ? 0 : list.length - 1) : (current + step + list.length) % list.length;
      list.forEach((item, i) => item.classList.toggle("active", i === next));
      list[next].id = list[next].id || `search-option-${next}`;
      box.setAttribute("aria-activedescendant", list[next].id);
      list[next].scrollIntoView({ block: "nearest" });
    };

    box.addEventListener("focus", show);
    box.addEventListener("input", show);
    document.addEventListener("click", (event) => {
      if (!search.contains(event.target)) hide();
    });
    search.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        hide();
        box.blur();
      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (drop.hidden) {
          show();
          return;
        }
        event.preventDefault();
        choose(event.key === "ArrowDown" ? 1 : -1);
      } else if (event.key === "Enter" && !drop.hidden) {
        const active = drop.querySelector(".active");
        if (active) {
          event.preventDefault();
          if (box.value.trim()) remember(box.value.trim());
          window.location.href = active.href;
        }
      }
    });
    search.addEventListener("submit", () => {
      const q = box.value.trim();
      if (q) remember(q);
    });
  }

  // Up to 1020 px wide the search box folds into a button; pressed, the box opens across the top bar, with
  // a back arrow to close it. Escape closes it too.
  const opener = document.querySelector("[data-search-open]");
  const bar = opener?.closest(".topbar");
  const field = bar?.querySelector('.search input[name="q"]');
  if (opener && bar && field) {
    const close = () => {
      bar.classList.remove("searching");
      opener.focus();
    };
    opener.addEventListener("click", (event) => {
      event.preventDefault();
      bar.classList.add("searching");
      field.focus();
    });
    bar.querySelector("[data-search-close]")?.addEventListener("click", close);
    field.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && bar.classList.contains("searching")) close();
    });
  }

  // Leaving the page closes its menus. Otherwise Back brings the page out of the browser's cache with the
  // menu still open from the click that left it.
  window.addEventListener("pagehide", () => {
    document.querySelectorAll("details.acct[open], details.lib-menu[open], details[data-nav-more][open], details.my-list-menu[open], details.frame-menu[open]").forEach((menu) => {
      menu.open = false;
    });
    document.querySelectorAll("[data-search-drop]").forEach((drop) => {
      drop.hidden = true;
      drop.closest("form")?.classList.remove("open");
    });
    document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
  });

  // Form dialogs (Add a field, Change password): a link with `data-open-dialog="<id>"` opens the dialog as a modal
  // (without this script it goes to the page with the dialog shown); `data-close-dialog` inside closes it, as does a
  // click on the backdrop. A dialog the server renders `open` with `data-show` (its form came back with errors)
  // is shown as a modal too.
  document.querySelectorAll("dialog[data-show][open]").forEach((dialog) => {
    dialog.close();
    dialog.showModal();
  });
  document.addEventListener("click", (event) => {
    const opener = event.target.closest("[data-open-dialog]");
    const dialog = opener && document.getElementById(opener.dataset.openDialog);
    if (dialog) {
      event.preventDefault();
      dialog.showModal();
      dialog.querySelector("input:not([type=hidden]):not([type=checkbox]):not([type=file])")?.focus();
      return;
    }
    const closer = event.target.closest("[data-close-dialog]");
    if (closer && closer.closest("dialog")) {
      event.preventDefault();
      closer.closest("dialog").close();
      return;
    }
    if (event.target.matches("dialog.form-dialog")) event.target.close();
  });

  // Disclosures (a plugin's details on Manage): a control with `data-disclosure="<id>"` opens and closes that
  // element by its `data-open`, which the page's CSS animates, and keeps it `inert` while closed. Without this
  // script the control is a link to the page with the element open.
  document.addEventListener("click", (event) => {
    const control = event.target.closest("[data-disclosure]");
    const target = control && document.getElementById(control.dataset.disclosure);
    if (!target) return;
    event.preventDefault();
    const open = target.dataset.open !== "true";
    target.dataset.open = String(open);
    target.inert = !open;
    control.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("keydown", (event) => {
    // A link standing in for a button (`role="button"`) answers Space as a button does.
    if (event.key === " " && event.target.matches?.("a[data-disclosure][role='button']")) {
      event.preventDefault();
      event.target.click();
    }
  });

  // Check now (Plugins): the answer can take seconds, so until the page is replaced its button and the panel's heading
  // say it's checking, and a second press does nothing.
  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form[data-checking]");
    if (!form || event.defaultPrevented) return;
    const button = form.querySelector("button");
    if (button.getAttribute("aria-disabled") === "true") {
      event.preventDefault();
      return;
    }
    const heading = form.closest(".pl-updates")?.querySelector("h2");
    const said = [button.querySelector("span"), heading].filter(Boolean).map((part) => [part, part.textContent]);
    button.setAttribute("aria-disabled", "true");
    said.forEach(([part]) => (part.textContent = part === heading ? "Checking for updates…" : "Checking…"));
    // Back brings the page out of the browser's cache as it was left.
    window.addEventListener("pageshow", (shown) => {
      if (!shown.persisted) return;
      button.removeAttribute("aria-disabled");
      said.forEach(([part, text]) => (part.textContent = text));
    }, { once: true });
  });

  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone && !document.cookie.split("; ").includes(`tz=${encodeURIComponent(zone)}`)) {
      document.cookie = `tz=${encodeURIComponent(zone)}; path=/; max-age=${60 * 60 * 24 * 365}; samesite=lax`;
    }
  } catch (_error) {
    // No Intl time zone: times are shown in UTC, and say so.
  }
})();
