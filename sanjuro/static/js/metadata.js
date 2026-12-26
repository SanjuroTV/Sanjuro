// Metadata pages. Everything here is an enhancement: without it the forms post as they are.
// - The list: ticks survive paging (kept per list in sessionStorage) and the bar counts them.
// - Value boxes ([data-suggest]) suggest existing values as you type; [data-multi] boxes take several, split by ";".
// - Editing several: a value's + and ✕ can't both be on.
(function () {
  const PREFIX = "md-ticks:";
  const CLEAR = "md-ticks-clear";

  function store() {
    try {
      return window.sessionStorage;
    } catch {
      return null;
    }
  }

  // ---- The list -------------------------------------------------------------------------------
  const list = document.querySelector("form[data-md-select]");
  if (list) {
    const storage = store();
    if (storage && storage.getItem(CLEAR)) {
      for (const key of Object.keys(storage)) if (key.startsWith(PREFIX)) storage.removeItem(key);
      storage.removeItem(CLEAR);
    }
    const key = PREFIX + (list.dataset.list || "");
    let ticked = new Set();
    try {
      ticked = new Set(JSON.parse((storage && storage.getItem(key)) || "[]"));
    } catch {
      ticked = new Set();
    }
    const boxes = [...list.querySelectorAll("input.md-tick")];
    const pageBox = list.querySelector("[data-md-page]");
    const all = list.querySelector("[data-md-all]");
    const count = list.querySelector("[data-md-count]");
    const clear = list.querySelector("[data-md-clear]");
    const edit = list.querySelector("[data-md-edit]");
    for (const box of boxes) box.checked = ticked.has(box.value);

    function save() {
      if (!storage) return;
      try {
        if (ticked.size) storage.setItem(key, JSON.stringify([...ticked]));
        else storage.removeItem(key);
      } catch {
        /* storage full or blocked: ticks just won't survive paging */
      }
    }

    function render() {
      const n = ticked.size;
      if (all && all.checked) {
        count.textContent = "Every matching video";
      } else {
        count.textContent = n ? `${n} ticked` : "Tick videos to edit them together";
      }
      if (clear) clear.hidden = !n;
      if (edit) edit.textContent = all && all.checked ? "Edit all…" : n ? `Edit ${n}…` : "Edit…";
      if (pageBox) pageBox.checked = boxes.length > 0 && boxes.every((box) => box.checked);
    }

    list.addEventListener("change", (event) => {
      const box = event.target;
      if (box.matches("input.md-tick")) {
        if (box.checked) ticked.add(box.value);
        else ticked.delete(box.value);
      } else if (box === pageBox) {
        for (const each of boxes) {
          each.checked = pageBox.checked;
          if (each.checked) ticked.add(each.value);
          else ticked.delete(each.value);
        }
      }
      save();
      render();
    });
    if (clear) {
      clear.addEventListener("click", () => {
        ticked.clear();
        for (const box of boxes) box.checked = false;
        if (all) all.checked = false;
        save();
        render();
      });
    }
    // Ticks from other pages go along as hidden fields.
    list.addEventListener("submit", () => {
      const here = new Set(boxes.map((box) => box.value));
      for (const id of ticked) {
        if (here.has(id)) continue;
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = "video_id";
        input.value = id;
        list.appendChild(input);
      }
    });
    render();
  }

  // Applying an edit to several clears the list's ticks: they've been dealt with.
  const bulk = document.querySelector("form.md-bulk");
  if (bulk) {
    bulk.addEventListener("submit", (event) => {
      const storage = store();
      if (storage && event.submitter && event.submitter.value === "apply") {
        try {
          storage.setItem(CLEAR, "1");
        } catch {
          /* ignore */
        }
      }
    });
    // A value can be added to all or removed from all, not both.
    bulk.addEventListener("change", (event) => {
      const box = event.target;
      if (!box.checked || !box.closest(".tok")) return;
      const other = box.closest(".tok").querySelector(box.closest(".add") ? ".remove input" : ".add input");
      if (other) other.checked = false;
    });
  }

  // ---- Suggestions -----------------------------------------------------------------------------
  const menu = document.createElement("ul");
  menu.className = "md-suggest";
  menu.setAttribute("role", "listbox");
  menu.hidden = true;
  document.body.appendChild(menu);
  let owner = null;
  let items = [];
  let active = -1;
  let timer = 0;
  let asked = 0;

  function lastPart(input) {
    const text = input.value;
    if (!input.hasAttribute("data-multi")) return text.trim();
    return text.slice(text.lastIndexOf(";") + 1).trim();
  }

  function close() {
    menu.hidden = true;
    menu.replaceChildren();
    items = [];
    active = -1;
    if (owner) owner.removeAttribute("aria-activedescendant");
  }

  function place(input) {
    const box = (input.closest(".toks") || input).getBoundingClientRect();
    menu.style.left = `${box.left + window.scrollX}px`;
    menu.style.top = `${box.bottom + window.scrollY + 4}px`;
    menu.style.minWidth = `${Math.max(box.width, 220)}px`;
  }

  function choose(value) {
    const input = owner;
    if (!input) return;
    if (input.chipAdd) {
      input.chipAdd(value);
      close();
      input.focus();
      return;
    }
    if (input.dataset.suggest === "folder") {
      // Picking a folder shows its subfolders next; Enter filters by what's in the box.
      input.value = value;
      close();
      input.focus();
      ask(input);
      return;
    }
    if (input.hasAttribute("data-multi")) {
      const cut = input.value.lastIndexOf(";");
      const head = cut >= 0 ? input.value.slice(0, cut + 1) + " " : "";
      input.value = `${head}${value}; `;
    } else {
      input.value = value;
    }
    close();
    input.focus();
    // A rail search box filters right away.
    if ((input.name === "value" || input.name === "series_title") && input.form && input.form.getAttribute("role") === "search") input.form.requestSubmit();
  }

  function highlight(index) {
    active = index;
    items.forEach((li, i) => li.setAttribute("aria-selected", i === index ? "true" : "false"));
  }

  async function ask(input) {
    const q = lastPart(input);
    if (!q && !input.hasAttribute("data-suggest-empty")) return close();
    const ticket = ++asked;
    let found = [];
    try {
      const url = `/library/metadata/values?field=${encodeURIComponent(input.dataset.suggest)}&q=${encodeURIComponent(q)}`;
      const response = await fetch(url, { headers: { Accept: "application/json" } });
      if (response.ok) found = await response.json();
    } catch {
      found = [];
    }
    if (ticket !== asked || document.activeElement !== input) return;
    owner = input;
    menu.replaceChildren();
    items = found.map((row, i) => {
      const li = document.createElement("li");
      li.id = `md-suggest-${i}`;
      li.setAttribute("role", "option");
      li.textContent = row.value;
      if (row.count !== null && row.count !== undefined) {
        const small = document.createElement("small");
        small.textContent = `${row.count.toLocaleString()} ${input.dataset.suggest === "series" ? "episode" : "video"}${row.count === 1 ? "" : "s"}`;
        li.appendChild(small);
      }
      li.addEventListener("mousedown", (event) => {
        event.preventDefault();
        choose(row.value);
      });
      menu.appendChild(li);
      return li;
    });
    if (!items.length) return close();
    place(input);
    menu.hidden = false;
    highlight(-1);
  }

  // A folder box suggests the top folders as soon as it's focused.
  document.addEventListener("focusin", (event) => {
    const input = event.target;
    if (input instanceof HTMLInputElement && input.hasAttribute("data-suggest-empty") && menu.hidden) ask(input);
  });
  document.addEventListener("input", (event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement) || !input.dataset.suggest) return;
    window.clearTimeout(timer);
    timer = window.setTimeout(() => ask(input), 150);
  });
  document.addEventListener("keydown", (event) => {
    if (menu.hidden || event.target !== owner) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      highlight((active + step + items.length) % items.length);
      owner.setAttribute("aria-activedescendant", items[active].id);
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      choose(items[active].firstChild.textContent);
    } else if (event.key === "Escape") {
      close();
    }
  });
  document.addEventListener("focusout", (event) => {
    if (event.target === owner) window.setTimeout(close, 100);
  });
  window.addEventListener("resize", close);

  // ---- Chips ----------------------------------------------------------------------------------
  // A [data-multi] box ("a; b; c") becomes chips with an entry box. The box stays in the form, hidden,
  // and always holds the chips joined by "; ", so the server reads it as before.
  function split(text) {
    const seen = new Set();
    const found = [];
    for (const part of (text || "").split(";")) {
      const value = part.trim().replace(/\s+/g, " ");
      if (value && !seen.has(value.toLowerCase())) {
        seen.add(value.toLowerCase());
        found.push(value);
      }
    }
    return found;
  }

  function chipify(field) {
    const label = field.id ? document.querySelector(`label[for="${field.id}"]`) : null;
    const name = (label && label.textContent.trim()) || field.getAttribute("aria-label") || "value";
    // In the editor for several, the box already sits in a .toks row of existing values: new chips go there.
    const inRow = field.closest(".toks");
    const row = inRow || document.createElement("div");
    if (!inRow) {
      row.className = "toks";
      field.before(row);
      row.appendChild(field);
    }
    const entry = document.createElement("input");
    entry.type = "text";
    entry.autocomplete = "off";
    entry.dataset.suggest = field.dataset.suggest;
    entry.placeholder = field.placeholder || `Add ${name.toLowerCase()}`;
    entry.setAttribute("aria-label", inRow ? field.getAttribute("aria-label") || `Add ${name}` : `Add ${name.toLowerCase()}`);
    if (field.id) {
      entry.id = `${field.id}-entry`;
      if (label) label.htmlFor = entry.id;
    }
    field.style.display = "none";
    const hint = field.closest(".fld") && field.closest(".fld").querySelector(".fld-head .state[data-chip-hint]");
    if (hint) hint.textContent = "Enter or “;” adds one";
    field.removeAttribute("data-suggest");
    field.after(entry);
    const added = Boolean(inRow);
    let values = split(field.value);
    let chips = [];

    function sync() {
      field.value = values.join("; ");
      field.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function render() {
      for (const chip of chips) chip.remove();
      chips = values.map((value, index) => {
        const chip = document.createElement("span");
        chip.className = added ? "tok added" : "tok";
        chip.append(value);
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "✕";
        remove.setAttribute("aria-label", `Remove ${value}`);
        remove.addEventListener("click", () => {
          values.splice(index, 1);
          render();
          sync();
          entry.focus();
        });
        chip.appendChild(remove);
        entry.before(chip);
        return chip;
      });
    }

    function add(text) {
      let grew = false;
      for (const value of split(text)) {
        if (!values.some((have) => have.toLowerCase() === value.toLowerCase())) {
          values.push(value);
          grew = true;
        }
      }
      entry.value = "";
      if (grew) {
        render();
        sync();
      }
    }

    entry.chipAdd = add;
    entry.addEventListener("keydown", (event) => {
      const choosing = !menu.hidden && owner === entry && active >= 0;
      if ((event.key === "Enter" && !choosing) || event.key === ";" || event.key === ",") {
        if (entry.value.trim()) {
          event.preventDefault();
          add(entry.value);
          close();
        } else if (event.key === "Enter") {
          event.preventDefault();  // an empty Enter doesn't submit half an edit
        }
      } else if (event.key === "Backspace" && !entry.value && values.length) {
        values.pop();
        render();
        sync();
      }
    });
    entry.addEventListener("paste", (event) => {
      const text = (event.clipboardData || window.clipboardData).getData("text");
      if (text.includes(";")) {
        event.preventDefault();
        add(text);
      }
    });
    // A half-typed value isn't lost when you click away or save.
    entry.addEventListener("blur", () => {
      if (entry.value.trim()) window.setTimeout(() => entry.value.trim() && add(entry.value), 150);
    });
    if (field.form) field.form.addEventListener("submit", () => entry.value.trim() && add(entry.value));
    row.addEventListener("click", (event) => {
      if (event.target === row) entry.focus();
    });
    render();
  }

  for (const field of document.querySelectorAll("[data-multi]")) chipify(field);
  // ---- One video: Series and episode shows while Kind is Episode ------------------------------------
  // Only episodes are in a series; saving another kind takes the video out of its series, and the note says so.
  const episodeOnly = document.querySelector("[data-episode-only]");
  if (episodeOnly) {
    const form = episodeOnly.closest("form");
    const leaves = form.querySelector("[data-leaves-series]");
    const sync = () => {
      const kind = form.querySelector('[name="kind"]:checked');
      const episode = !kind || kind.value === "episode";
      episodeOnly.dataset.open = episode ? "true" : "false";
      episodeOnly.toggleAttribute("inert", !episode);
      if (leaves) leaves.hidden = episode;
    };
    form.addEventListener("change", (event) => {
      if (event.target.name === "kind") sync();
    });
    // As the page opens, without the slide.
    episodeOnly.style.transition = "none";
    sync();
    requestAnimationFrame(() => requestAnimationFrame(() => (episodeOnly.style.transition = "")));
  }
})();
