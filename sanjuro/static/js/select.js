// Select mode: tick cards anywhere (the Select button in a page's head, Cmd/Ctrl+A, Cmd/Ctrl-click
// or a long-press; Esc or Done leaves), then add
// them to a collection or My List at once (web/browse/select.py). See docs/plans/2026-12-01-16-00-01-select-cards.md.
//
// A card is `li[data-select]`, its value `v:<video id>` or `s:<series id>`. A list that can be added whole
// (Browse, a field's or genre's videos, All movies) carries `data-select-rules` and `data-select-count` on its
// grid: "Select all N matching" then sends the list's rules and the unticked ids instead of ids.
(function () {
  const config = document.querySelector("[data-select-config]");
  if (!config || document.querySelector("[data-collection-edit]")) return;
  const canPersonal = config.dataset.personal === "1";
  const canLibrary = config.dataset.library === "1";
  const editUrl = config.dataset.editUrl || "";
  const KEY = `select:${location.pathname}${location.search}`;
  const LONG_PRESS_MS = 500;
  const TOAST_MS = 8000;

  const state = { on: false, picked: new Set(), all: false, except: new Set(), last: null };

  function cards() {
    return [...document.querySelectorAll("li[data-select]")];
  }
  if (!cards().length && !document.querySelector("[data-page-grid]")) return;

  function token() {
    const field = document.querySelector('input[name="csrf_token"]');
    return field ? field.value : "";
  }

  function listInfo() {
    const grid = document.querySelector("[data-select-rules]");
    return grid ? { rules: grid.dataset.selectRules, count: Number(grid.dataset.selectCount || 0) } : null;
  }

  // Forget other lists' selections; keep this one's across a reload.
  for (let i = sessionStorage.length - 1; i >= 0; i--) {
    const name = sessionStorage.key(i);
    if (name && name.startsWith("select:") && name !== KEY) sessionStorage.removeItem(name);
  }

  function save() {
    if (!state.on) {
      sessionStorage.removeItem(KEY);
      return;
    }
    sessionStorage.setItem(KEY, JSON.stringify({ picked: [...state.picked], all: state.all, except: [...state.except] }));
  }

  function isPicked(value) {
    if (state.all && listInfo() && value.startsWith("v:")) return !state.except.has(value);
    return state.picked.has(value);
  }

  function count() {
    const info = listInfo();
    return state.all && info ? Math.max(0, info.count - state.except.size) : state.picked.size;
  }

  // --- The bar -----------------------------------------------------------------------------------------

  const bar = document.createElement("div");
  bar.className = "select-bar";
  bar.setAttribute("role", "region");
  bar.setAttribute("aria-label", "Selected cards");
  bar.hidden = true;
  bar.innerHTML = `
    <span class="select-count" aria-live="polite" data-sel-count></span>
    <button type="button" class="select-link" data-sel-all hidden></button>
    <span class="select-actions">
      <button type="button" class="select-btn primary" data-sel-add>${canPersonal || !canLibrary ? "Add to playlist…" : "Add to shelf…"}</button>
      <button type="button" class="select-btn secondary" data-sel-my-list>My List</button>
      ${editUrl ? '<button type="button" class="select-btn secondary" data-sel-edit>Edit…</button>' : ""}
      <button type="button" class="select-btn secondary quiet" data-sel-clear>Clear</button>
      <button type="button" class="select-btn secondary quiet" data-sel-done>Done</button>
      <details class="select-more">
        <summary class="select-btn" aria-label="More">⋯</summary>
        <div class="select-more-menu">
          <button type="button" data-sel-my-list>My List</button>
          ${editUrl ? '<button type="button" data-sel-edit>Edit…</button>' : ""}
          <button type="button" data-sel-clear>Clear</button>
          <button type="button" data-sel-done>Done</button>
        </div>
      </details>
    </span>`;
  document.body.append(bar);

  function render() {
    document.body.classList.toggle("selecting", state.on);
    bar.hidden = !state.on;
    document.querySelectorAll("[data-select-start]").forEach((b) => b.setAttribute("aria-pressed", state.on ? "true" : "false"));
    for (const card of cards()) decorate(card);
    const n = count();
    bar.querySelector("[data-sel-count]").textContent = state.all ? `All ${n.toLocaleString()} selected` : `${n.toLocaleString()} selected`;
    const info = listInfo();
    const allButton = bar.querySelector("[data-sel-all]");
    // Offered once something is ticked, or straight away when the list's Select button started it.
    allButton.hidden = !info || (!state.all && (info.count <= state.picked.size || (state.picked.size === 0 && !state.fromButton)));
    allButton.textContent = state.all ? "Tick cards instead" : `Select all ${info ? info.count.toLocaleString() : ""} matching`;
    const empty = n === 0;
    bar.querySelectorAll("[data-sel-add], [data-sel-my-list]").forEach((b) => (b.disabled = empty));
    bar.querySelectorAll("[data-sel-edit]").forEach((b) => {
      const videos = [...state.picked].some((v) => v.startsWith("v:"));
      b.disabled = state.all || !videos;
      b.title = state.all ? "Tick cards to edit them" : "";
    });
    save();
  }

  function decorate(card) {
    let check = card.querySelector(":scope > .select-check");
    if (!state.on) {
      if (check) check.remove();
      card.classList.remove("is-picked");
      return;
    }
    const picked = isPicked(card.dataset.select);
    if (!check) {
      check = document.createElement("button");
      check.type = "button";
      check.className = "select-check";
      const title = card.querySelector(".card-title");
      check.setAttribute("aria-label", `Select ${title ? title.textContent.trim() : "this"}`);
      card.prepend(check);
    }
    check.setAttribute("aria-pressed", picked ? "true" : "false");
    card.classList.toggle("is-picked", picked);
  }

  function start() {
    if (state.on) return;
    state.on = true;
    render();
  }

  function stop() {
    state.on = false;
    state.fromButton = false;
    state.picked.clear();
    state.except.clear();
    state.all = false;
    state.last = null;
    render();
  }

  function setPicked(value, on) {
    if (state.all && listInfo() && value.startsWith("v:")) {
      if (on) state.except.delete(value);
      else state.except.add(value);
    } else if (on) state.picked.add(value);
    else state.picked.delete(value);
  }

  function toggle(card, range) {
    const value = card.dataset.select;
    const on = !isPicked(value);
    if (range && state.last) {
      const all = cards();
      const from = all.findIndex((c) => c.dataset.select === state.last);
      const to = all.indexOf(card);
      if (from >= 0 && to >= 0) {
        const [a, b] = from < to ? [from, to] : [to, from];
        for (const c of all.slice(a, b + 1)) setPicked(c.dataset.select, on);
      }
    }
    setPicked(value, on);
    state.last = value;
    render();
  }

  function selectLoaded() {
    start();
    for (const card of cards()) setPicked(card.dataset.select, true);
    render();
  }

  // --- Entering, ticking, leaving ------------------------------------------------------------------------

  // The Select button on a list page starts select mode with nothing ticked; it's hidden without this script.
  document.querySelectorAll("[data-select-start]").forEach((button) => {
    button.hidden = false;
    button.addEventListener("click", () => {
      if (state.on) stop();
      else {
        state.fromButton = true;
        start();
      }
    });
  });
  let suppressClick = false;

  document.addEventListener(
    "click",
    (event) => {
      if (suppressClick) {
        suppressClick = false;
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      const card = event.target.closest("li[data-select]");
      if (!card || event.target.closest(".select-bar, .select-dialog")) return;
      if (!state.on && !(event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      event.stopPropagation();
      start();
      toggle(card, event.shiftKey);
    },
    true,
  );

  function editable(target) {
    return target.closest("input, textarea, select, [contenteditable=''], [contenteditable='true']");
  }

  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "a" && !editable(event.target) && cards().length) {
      if (document.querySelector("dialog[open]")) return;
      event.preventDefault();
      selectLoaded();
    } else if (event.key === "Escape" && state.on && !document.querySelector("dialog[open]")) {
      stop();
    }
  });

  let pressTimer = 0;
  let pressAt = null;
  document.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "mouse") return;
    const card = event.target.closest("li[data-select]");
    if (!card) return;
    pressAt = { x: event.clientX, y: event.clientY };
    window.clearTimeout(pressTimer);
    pressTimer = window.setTimeout(() => {
      pressAt = null;
      suppressClick = true;
      if (navigator.vibrate) navigator.vibrate(10);
      start();
      toggle(card, false);
    }, LONG_PRESS_MS);
  });
  const cancelPress = () => {
    window.clearTimeout(pressTimer);
    pressAt = null;
  };
  document.addEventListener("pointermove", (event) => {
    if (pressAt && Math.hypot(event.clientX - pressAt.x, event.clientY - pressAt.y) > 10) cancelPress();
  });
  document.addEventListener("pointerup", () => {
    window.clearTimeout(pressTimer);
    if (!suppressClick) pressAt = null;
  });
  document.addEventListener("pointercancel", cancelPress);
  document.addEventListener("contextmenu", (event) => {
    if (suppressClick && event.target.closest("li[data-select]")) event.preventDefault();
  });

  bar.addEventListener("click", (event) => {
    const target = event.target.closest("button");
    if (!target) return;
    const details = bar.querySelector(".select-more");
    if (details && target.closest(".select-more-menu")) details.open = false;
    if (target.matches("[data-sel-all]")) {
      state.all = !state.all;
      state.except.clear();
      if (!state.all) state.picked = new Set(cards().map((c) => c.dataset.select));
      render();
    } else if (target.matches("[data-sel-clear]")) {
      state.picked.clear();
      state.except.clear();
      state.all = false;
      render();
    } else if (target.matches("[data-sel-done]")) {
      stop();
    } else if (target.matches("[data-sel-add]")) {
      openDialog();
    } else if (target.matches("[data-sel-my-list]")) {
      send({ my_list: "1" });
    } else if (target.matches("[data-sel-edit]")) {
      edit();
    }
  });

  // Cards the next page brings in (pager.js) join the selection's look.
  new MutationObserver(() => {
    if (state.on) for (const card of cards()) if (!card.querySelector(":scope > .select-check")) decorate(card);
  }).observe(document.body, { childList: true, subtree: true });

  // --- Sending ---------------------------------------------------------------------------------------------

  function payload(data) {
    const info = listInfo();
    if (state.all && info) {
      data.append("all", "1");
      data.append("rules", info.rules);
      for (const value of state.except) data.append("except", value.slice(2));
    } else {
      const order = cards().map((c) => c.dataset.select);
      const seen = new Set();
      for (const value of [...order, ...state.picked]) {
        if (state.picked.has(value) && !seen.has(value)) {
          seen.add(value);
          data.append("item", value);
        }
      }
    }
    return data;
  }

  async function post(url, data) {
    data.append("csrf_token", token());
    const response = await fetch(url, {
      method: "POST",
      body: data,
      headers: { Accept: "application/json", "X-CSRFToken": token() },
    });
    let body = {};
    try {
      body = await response.json();
    } catch {
      body = { error: "That didn’t work. Try again." };
    }
    if (!response.ok && !body.error) body.error = "That didn’t work. Try again.";
    return body;
  }

  async function send(fields) {
    const data = new FormData();
    for (const [name, value] of Object.entries(fields)) data.append(name, value);
    payload(data);
    const result = await post(config.dataset.addUrl, data);
    if (result.error) {
      showToast(result.error);
      return false;
    }
    stop();
    showToast(result.message, result);
    return true;
  }

  function edit() {
    const form = document.createElement("form");
    form.method = "post";
    form.action = editUrl;
    const add = (name, value) => {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      form.append(input);
    };
    add("csrf_token", token());
    add("next", location.pathname + location.search);
    for (const value of state.picked) if (value.startsWith("v:")) add("video_id", value.slice(2));
    document.body.append(form);
    stop();
    form.submit();
  }

  // --- The toast -------------------------------------------------------------------------------------------

  const toast = document.createElement("div");
  toast.className = "select-toast";
  toast.setAttribute("role", "status");
  toast.setAttribute("aria-live", "polite");
  toast.hidden = true;
  document.body.append(toast);
  let toastTimer = 0;

  function showToast(message, result) {
    toast.innerHTML = "";
    const text = document.createElement("span");
    text.textContent = message;
    toast.append(text);
    if (result && result.collection) {
      const open = document.createElement("a");
      open.href = result.collection.url;
      open.textContent = "Open";
      toast.append(open);
    }
    if (result && result.run) {
      const run = document.createElement("a");
      run.href = result.run;
      run.textContent = "Progress";
      toast.append(run);
    }
    if (result && result.undo) {
      const undo = document.createElement("button");
      undo.type = "button";
      undo.textContent = "Undo";
      undo.addEventListener("click", async () => {
        const data = new FormData();
        for (const [name, value] of Object.entries(result.undo.fields)) data.append(name, value);
        const done = await post(result.undo.url, data);
        if (done.refresh) return reloadWith(done.message);
        showToast(done.error || done.message);
      });
      toast.append(undo);
    }
    toast.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => (toast.hidden = true), TOAST_MS);
  }
  // A set changed (videos moved in or out): what this page shows changed with it, so it reloads, and the toast
  // shows again after.
  const TOAST_KEY = "select-toast";
  function reloadWith(message, result) {
    try {
      sessionStorage.setItem(TOAST_KEY, JSON.stringify({ message, result: result || null }));
    } catch {
      // Without storage the page still reloads; only the toast is lost.
    }
    location.reload();
  }
  try {
    const waiting = JSON.parse(sessionStorage.getItem(TOAST_KEY) || "null");
    sessionStorage.removeItem(TOAST_KEY);
    if (waiting) showToast(waiting.message, waiting.result);
  } catch {
    // Nothing to show.
  }
  toast.addEventListener("mouseenter", () => window.clearTimeout(toastTimer));
  toast.addEventListener("mouseleave", () => (toastTimer = window.setTimeout(() => (toast.hidden = true), TOAST_MS / 2)));

  // --- Add to collection ------------------------------------------------------------------------------------

  const dialog = document.createElement("dialog");
  dialog.className = "select-dialog";
  dialog.setAttribute("aria-labelledby", "select-dialog-title");
  dialog.innerHTML = `
    <form method="dialog" data-sel-form>
      <h2 id="select-dialog-title" data-sel-title>Add to…</h2>
      <div class="seg select-sides" role="radiogroup" aria-label="Playlists or shelves" data-sel-sides hidden>
        <label><input type="radio" name="side" value="personal"> Playlists</label>
        <label><input type="radio" name="side" value="library"> Shelves</label>
      </div>
      <input type="search" name="q" class="select-search" placeholder="Find or name one" aria-label="Find or name a playlist or shelf" autocomplete="off">
      <ul class="select-choices" data-sel-choices role="radiogroup" aria-label="Choices"></ul>
      <label class="select-create-set" data-sel-set hidden><input type="checkbox" name="is_set" value="1"><span>Make it a video set</span><small>Its videos leave Videos and are found in the set.</small></label>
      <p class="select-error" data-sel-error hidden></p>
      <div class="select-dialog-actions">
        <button type="button" class="select-btn quiet" data-sel-cancel>Cancel</button>
        <button type="submit" class="select-btn primary" data-sel-submit disabled>Add</button>
      </div>
    </form>`;
  document.body.append(dialog);
  const dialogForm = dialog.querySelector("[data-sel-form]");
  const searchBox = dialog.querySelector('[name="q"]');
  // The side used last, as the one-card picker remembers it.
  const SIDE = "select-side";
  let side = localStorage.getItem(SIDE);
  if (!(side === "personal" ? canPersonal : side === "library" ? canLibrary : false)) side = canPersonal ? "personal" : "library";
  let exact = false;
  let searchTimer = 0;

  function chosen() {
    return dialog.querySelector('[name="collection_id"]:checked');
  }

  function syncDialog() {
    const name = searchBox.value.trim();
    const creating = !chosen() && name !== "" && !exact;
    const submit = dialog.querySelector("[data-sel-submit]");
    submit.disabled = !chosen() && !creating;
    const n = count().toLocaleString();
    submit.textContent = creating ? `Create and add ${n}` : `Add ${n}`;
    dialog.querySelector("[data-sel-set]").hidden = !(creating && side === "library");
  }

  async function loadChoices() {
    const url = new URL(config.dataset.choicesUrl, location.origin);
    url.searchParams.set("side", side);
    url.searchParams.set("q", searchBox.value.trim());
    const response = await fetch(url, { headers: { Accept: "application/json" } });
    if (!response.ok) return;
    const found = await response.json();
    exact = found.exact;
    const list = dialog.querySelector("[data-sel-choices]");
    list.innerHTML = "";
    for (const choice of found.choices) {
      const item = document.createElement("li");
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "collection_id";
      input.value = choice.id;
      const title = document.createElement("span");
      title.textContent = choice.title;
      label.append(input, title);
      if (choice.set) {
        const tag = document.createElement("small");
        tag.textContent = "Video set";
        label.append(tag);
      }
      item.append(label);
      list.append(item);
    }
    if (!found.choices.length) {
      const item = document.createElement("li");
      item.className = "select-none";
      item.textContent = searchBox.value.trim() ? "None start with that, so it’ll be created." : "None yet. Type a name to create one.";
      list.append(item);
    }
    syncDialog();
  }

  function openDialog() {
    const n = count().toLocaleString();
    dialog.querySelector("[data-sel-title]").textContent = `Add ${n} to…`;
    const sides = dialog.querySelector("[data-sel-sides]");
    sides.hidden = !(canPersonal && canLibrary);
    sides.querySelector(`[value="${side}"]`).checked = true;
    searchBox.value = "";
    dialog.querySelector('[name="is_set"]').checked = false;
    dialog.querySelector("[data-sel-error]").hidden = true;
    dialog.showModal();
    searchBox.focus();
    loadChoices();
  }

  dialog.addEventListener("change", (event) => {
    if (event.target.name === "side") {
      side = event.target.value;
      localStorage.setItem(SIDE, side);
      loadChoices();
    }
    syncDialog();
  });
  searchBox.addEventListener("input", () => {
    dialog.querySelectorAll('[name="collection_id"]').forEach((input) => (input.checked = false));
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(loadChoices, 200);
    syncDialog();
  });
  dialog.querySelector("[data-sel-cancel]").addEventListener("click", () => dialog.close());
  dialogForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fields = { side };
    const picked = chosen();
    if (picked) fields.collection_id = picked.value;
    else {
      fields.title = searchBox.value.trim();
      if (dialog.querySelector('[name="is_set"]').checked && side === "library") fields.is_set = "1";
    }
    const submit = dialog.querySelector("[data-sel-submit]");
    submit.disabled = true;
    const data = new FormData();
    for (const [name, value] of Object.entries(fields)) data.append(name, value);
    payload(data);
    const result = await post(config.dataset.addUrl, data);
    if (result.error) {
      const error = dialog.querySelector("[data-sel-error]");
      error.textContent = result.error;
      error.hidden = false;
      syncDialog();
      return;
    }
    dialog.close();
    stop();
    if (result.refresh) return reloadWith(result.message, result);
    showToast(result.message, result);
  });

  // --- Starting -------------------------------------------------------------------------------------------

  try {
    const kept = JSON.parse(sessionStorage.getItem(KEY) || "null");
    if (kept) {
      state.on = true;
      state.picked = new Set(kept.picked || []);
      state.all = Boolean(kept.all);
      state.except = new Set(kept.except || []);
    }
  } catch {
    sessionStorage.removeItem(KEY);
  }
  render();
})();
