// Edit mode for a hand-ordered collection. The form still submits without this script.
// Further pages of tiles arrive as you scroll (pager.js), so a tile can be dragged anywhere among the
// tiles loaded so far; To front and To back reach the ends of the whole collection.
(function () {
  const form = document.querySelector("[data-collection-edit]");
  if (!form) return;
  const grid = form.querySelector("[data-edit-grid]");
  const title = form.querySelector("[data-title]");
  const description = form.querySelector("[data-description]");
  const dirtyNote = form.querySelector("[data-dirty]");
  const titleError = form.querySelector("[data-title-error]");
  const save = form.querySelector("[data-save]");
  const tray = form.querySelector("[data-removed-tray]");
  const trayList = form.querySelector("[data-removed]");
  const firstPage = !grid || grid.dataset.firstPage === "1";
  let lastPage = !grid || grid.dataset.lastPage === "1";
  const initialTitle = title.value;
  const initialDescription = description.value;
  // The settings panel: Visible to and, for a library collection, a hint that follows it.
  const settings = form.querySelector("[data-edit-settings]");
  function settingsKey() {
    if (!settings) return "";
    return [...settings.querySelectorAll("input")]
      .map((input) => `${input.name}=${input.value}:${input.checked}:${input.disabled}`)
      .join();
  }
  function showHints() {
    if (!settings) return;
    const checked = settings.querySelector("[data-visibility]:checked");
    const hidden = checked ? checked.value !== "public" : false;
    settings.querySelectorAll("[data-when]").forEach((hint) => {
      hint.hidden = hint.dataset.when !== (hidden ? "hidden" : "visible");
    });
  }
  const initialSettings = settingsKey();

  function cards() {
    return grid ? [...grid.querySelectorAll(":scope > .card:not(.removed):not(.drag-ghost)")] : [];
  }

  // Moves slide: measure every tile, change the order, then animate each tile from where it was.
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const SLIDE = { duration: 220, easing: "cubic-bezier(0.2, 0.7, 0.3, 1)" };

  function rearrange(change) {
    const before = new Map(cards().map((card) => [card, card.getBoundingClientRect()]));
    change();
    if (reduceMotion.matches) return;
    for (const [card, was] of before) {
      if (card.classList.contains("removed")) continue;
      const now = card.getBoundingClientRect();
      const dx = was.left - now.left;
      const dy = was.top - now.top;
      if (Math.abs(dx) < 1 && Math.abs(dy) < 1) continue;
      card.getAnimations().forEach((animation) => animation.cancel());
      card.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], SLIDE);
    }
  }

  const startIds = cards().map((card) => card.dataset.id);
  let serverError = !titleError.hidden;

  function grow() {
    description.style.height = "auto";
    description.style.height = `${description.scrollHeight}px`;
  }

  function orderKey() {
    return cards()
      .map((card) => card.dataset.id)
      .join();
  }

  function sync() {
    const list = cards();
    list.forEach((card, index) => {
      const place = card.dataset.place || "";
      const front = card.querySelector("[data-front]");
      const back = card.querySelector("[data-back]");
      if (front) front.disabled = index === 0 && (firstPage || place === "front");
      if (back) back.disabled = index === list.length - 1 && (lastPage || place === "back");
      const frontBadge = card.querySelector('[data-badge="front"]');
      const backBadge = card.querySelector('[data-badge="back"]');
      if (frontBadge) frontBadge.hidden = place !== "front";
      if (backBadge) backBadge.hidden = place !== "back";
    });
    const dirty =
      title.value !== initialTitle ||
      description.value !== initialDescription ||
      orderKey() !== startIds.join() ||
      trayList.children.length > 0 ||
      list.some((card) => card.dataset.place) ||
      settingsKey() !== initialSettings;
    dirtyNote.hidden = !dirty;
    const empty = title.value.trim() === "";
    save.disabled = empty;
    if (empty) {
      titleError.textContent = "Give it a title.";
      titleError.hidden = false;
    } else if (title.value !== initialTitle) {
      serverError = false;
      titleError.hidden = true;
    } else {
      titleError.hidden = !serverError;
    }
    form.dataset.dirty = dirty ? "1" : "";
  }

  function moveBefore(card, anchor) {
    if (anchor === card) return;
    grid.insertBefore(card, anchor);
  }

  function toFront(card) {
    card.dataset.place = firstPage ? "" : "front";
    rearrange(() => grid.prepend(card));
    sync();
  }

  function toBack(card) {
    card.dataset.place = lastPage ? "" : "back";
    rearrange(() => grid.appendChild(card));
    sync();
  }

  function removeCard(card) {
    rearrange(() => card.classList.add("removed"));
    card.dataset.place = "";
    const input = card.querySelector('input[name="item"]');
    if (input) input.name = "remove";
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "undo";
    pill.textContent = `${card.dataset.title} · Undo`;
    pill.addEventListener("click", () => {
      if (input) input.name = "item";
      pill.remove();
      const home = Number(card.dataset.home);
      const visible = cards();
      rearrange(() => {
        card.classList.remove("removed");
        moveBefore(card, visible[home] || null);
      });
      if (!reduceMotion.matches) {
        card.animate([{ opacity: 0, transform: "scale(0.92)" }, { opacity: 1, transform: "none" }], SLIDE);
      }
      if (!trayList.children.length) tray.hidden = true;
      sync();
    });
    tray.hidden = false;
    trayList.appendChild(pill);
    sync();
  }

  // The next page's tiles, from pager.js: they join the order as loaded, after this page's. Tiles sent
  // to the back stay last, behind them.
  if (grid) {
    grid.addEventListener("pager:append", (event) => {
      const added = event.detail.items.filter((item) => item.matches(".card"));
      const before = cards().length - added.length;
      added.forEach((card, index) => {
        card.dataset.home = String(before + index);
        startIds.push(card.dataset.id);
      });
      if (event.detail.done) lastPage = true;
      const sentBack = cards().filter((card) => card.dataset.place === "back");
      grid.append(...sentBack);
      sync();
    });
  }

  title.addEventListener("input", sync);
  if (settings) {
    settings.addEventListener("change", () => {
      showHints();
      sync();
    });
  }
  description.addEventListener("input", grow);
  description.addEventListener("input", sync);
  grow();

  if (grid) {
    grid.addEventListener("click", (event) => {
      const card = event.target.closest(".card");
      if (!card || card.classList.contains("removed")) return;
      if (event.target.closest("[data-front]")) toFront(card);
      else if (event.target.closest("[data-back]")) toBack(card);
      else if (event.target.closest("[data-remove]")) removeCard(card);
    });

    grid.addEventListener("keydown", (event) => {
      const grip = event.target.closest(".grip");
      if (!grip) return;
      const card = grip.closest(".card");
      const list = cards();
      const index = list.indexOf(card);
      let next = null;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") next = index + 1;
      else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = index - 1;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = list.length - 1;
      else return;
      event.preventDefault();
      if (next < 0 || next >= list.length || next === index) return;
      card.dataset.place = "";
      const anchor = list[next];
      rearrange(() => {
        if (next > index) moveBefore(card, anchor.nextElementSibling);
        else moveBefore(card, anchor);
      });
      grip.focus();
      sync();
    });

    // Dragging. A mouse can pick a tile up anywhere but its buttons; touch and pens use the grip,
    // so a finger on a tile still scrolls the page. The tile starts moving after a few pixels,
    // so a plain click does nothing. A lifted copy follows the pointer while the tile itself
    // stays in the grid as the gap where it will land; Escape puts it back.
    const THRESHOLD = 5;
    const EDGE = 72; // pixels from the window's top or bottom where the page scrolls
    let press = null;
    let drag = null;

    grid.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || drag) return;
      const button = event.target.closest("button");
      const onGrip = button && button.classList.contains("grip");
      if (button && !onGrip) return;
      if (event.pointerType !== "mouse" && !onGrip) return;
      const card = event.target.closest(".card");
      if (!card || card.classList.contains("removed")) return;
      press = { card, pointer: event.pointerId, x: event.clientX, y: event.clientY };
      card.setPointerCapture(event.pointerId);
    });

    grid.addEventListener("pointermove", (event) => {
      if (drag && event.pointerId === drag.pointer) {
        drag.x = event.clientX;
        drag.y = event.clientY;
        return;
      }
      if (!press || event.pointerId !== press.pointer) return;
      if (Math.hypot(event.clientX - press.x, event.clientY - press.y) < THRESHOLD) return;
      startDrag(press, event);
      press = null;
    });

    function startDrag(start, event) {
      const card = start.card;
      const rect = card.getBoundingClientRect();
      const ghost = card.cloneNode(true);
      ghost.classList.add("drag-ghost");
      ghost.removeAttribute("data-id");
      ghost.querySelectorAll("input, select, noscript").forEach((el) => el.remove());
      ghost.querySelectorAll("button").forEach((el) => (el.tabIndex = -1));
      ghost.setAttribute("aria-hidden", "true");
      ghost.style.width = `${rect.width}px`;
      ghost.style.height = `${rect.height}px`;
      ghost.style.left = `${rect.left}px`;
      ghost.style.top = `${rect.top}px`;
      grid.appendChild(ghost);
      drag = {
        card,
        ghost,
        pointer: start.pointer,
        dx: start.x - rect.left,
        dy: start.y - rect.top,
        x: event.clientX,
        y: event.clientY,
        home: card.nextElementSibling,
        frame: 0,
      };
      card.dataset.place = "";
      card.classList.add("dragging");
      grid.classList.add("is-dragging");
      drag.frame = requestAnimationFrame(tick);
    }

    function tick() {
      if (!drag) return;
      drag.ghost.style.left = `${drag.x - drag.dx}px`;
      drag.ghost.style.top = `${drag.y - drag.dy}px`;
      if (drag.y < EDGE) window.scrollBy(0, -Math.ceil((EDGE - drag.y) / 4));
      else if (drag.y > window.innerHeight - EDGE) window.scrollBy(0, Math.ceil((drag.y - (window.innerHeight - EDGE)) / 4));
      retarget();
      drag.frame = requestAnimationFrame(tick);
    }

    // The tile whose slot is nearest the pointer, measured from the layout (offsets ignore
    // the slide animations, so tiles in motion don't make the target flicker).
    function retarget() {
      const list = cards();
      const box = grid.getBoundingClientRect();
      const x = drag.x - box.left;
      const y = drag.y - box.top;
      let nearest = null;
      let best = Infinity;
      for (const card of list) {
        const left = card.offsetLeft;
        const top = card.offsetTop;
        const dx = Math.max(left - x, 0, x - (left + card.offsetWidth));
        const dy = Math.max(top - y, 0, y - (top + card.offsetHeight));
        const distance = dx * dx + dy * dy;
        if (distance < best) {
          best = distance;
          nearest = card;
        }
      }
      if (!nearest || nearest === drag.card) return;
      const from = list.indexOf(drag.card);
      const to = list.indexOf(nearest);
      rearrange(() => moveBefore(drag.card, to > from ? nearest.nextElementSibling : nearest));
    }

    function endDrag(cancelled) {
      const { card, ghost, home } = drag;
      cancelAnimationFrame(drag.frame);
      drag = null;
      if (cancelled) rearrange(() => moveBefore(card, home));
      grid.classList.remove("is-dragging");
      const settle = () => {
        ghost.remove();
        card.classList.remove("dragging");
      };
      if (reduceMotion.matches) {
        settle();
      } else {
        const target = card.getBoundingClientRect();
        const glide = ghost.animate(
          [
            { left: ghost.style.left, top: ghost.style.top, transform: getComputedStyle(ghost).transform },
            { left: `${target.left}px`, top: `${target.top}px`, transform: "none" },
          ],
          { duration: 180, easing: "cubic-bezier(0.2, 0.7, 0.3, 1)", fill: "forwards" },
        );
        glide.onfinish = settle;
        glide.oncancel = settle;
      }
      sync();
    }

    function release(event) {
      if (press && event.pointerId === press.pointer) press = null;
      if (drag && event.pointerId === drag.pointer) endDrag(event.type === "pointercancel");
    }

    grid.addEventListener("pointerup", release);
    grid.addEventListener("pointercancel", release);
    document.addEventListener("keydown", (event) => {
      if (drag && event.key === "Escape") {
        event.preventDefault();
        endDrag(true);
      }
    });
  }

  form.addEventListener("submit", (event) => {
    if (title.value.trim() === "") {
      event.preventDefault();
      titleError.hidden = false;
      title.focus();
      return;
    }
    form.querySelectorAll('input[name="front"], input[name="back"]').forEach((input) => input.remove());
    for (const card of cards()) {
      if (card.dataset.place !== "front" && card.dataset.place !== "back") continue;
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = card.dataset.place;
      input.value = card.dataset.id;
      form.appendChild(input);
    }
    form.dataset.dirty = "";
  });

  const cancel = form.querySelector(".cancel");
  if (cancel) {
    cancel.addEventListener("click", () => {
      form.dataset.dirty = "";
    });
  }

  window.addEventListener("beforeunload", (event) => {
    if (form.dataset.dirty !== "1") return;
    event.preventDefault();
    event.returnValue = "";
  });

  sync();
})();
