// Hover and press effects.
// - Cards: the hover plate (CSS `li.card::before`) splashes out from where the pointer came in.
// - Cards and the watch page's action buttons: a press sends a ripple out from the press point.
// Without this script the plate grows from the card's centre and presses don't ripple.
(function () {
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  // A card's plate and ripples sit this far outside it (CSS `inset: -6px -5px -8px`).
  const PLATE_TOP = 6;
  const PLATE_LEFT = 5;
  const BUTTONS = ".watch-actions button, .watch-actions a";

  function cardOf(target) {
    const card = target instanceof Element ? target.closest("li.card") : null;
    if (!card || card.classList.contains("drag-ghost") || card.closest(".grid.editing")) return null;
    return card;
  }

  // What a press at `target` ripples: a watch-page button, or the card around it.
  function hostOf(target) {
    const button = target instanceof Element ? target.closest(BUTTONS) : null;
    if (button) return { host: button, top: 0, left: 0 };
    const card = cardOf(target);
    if (!card) return null;
    // A press on a card's own controls (My List, ⋮) ripples the card only when it isn't a button.
    if (target.closest("button, summary")) return null;
    return { host: card, top: PLATE_TOP, left: PLATE_LEFT };
  }

  document.addEventListener("pointerover", (event) => {
    const card = cardOf(event.target);
    if (!card || card.contains(event.relatedTarget)) return;
    const rect = card.getBoundingClientRect();
    card.style.setProperty("--splash-x", `${event.clientX - rect.left + PLATE_LEFT}px`);
    card.style.setProperty("--splash-y", `${event.clientY - rect.top + PLATE_TOP}px`);
  });

  function ripple(found, clientX, clientY) {
    const { host, top, left } = found;
    let box = host.querySelector(":scope > .ripples");
    if (!box) {
      box = document.createElement("span");
      box.className = "ripples";
      box.setAttribute("aria-hidden", "true");
      host.prepend(box);
    }
    const rect = host.getBoundingClientRect();
    const x = clientX - rect.left + left;
    const y = clientY - rect.top + top;
    const width = box.offsetWidth;
    const height = box.offsetHeight;
    const radius = Math.hypot(Math.max(x, width - x), Math.max(y, height - y));
    const dot = document.createElement("span");
    dot.className = "ripple";
    dot.style.left = `${x}px`;
    dot.style.top = `${y}px`;
    dot.style.width = dot.style.height = `${radius * 2}px`;
    box.appendChild(dot);
    const grow = dot.animate(
      [{ transform: "translate(-50%, -50%) scale(0)" }, { transform: "translate(-50%, -50%) scale(1)" }],
      { duration: 380, easing: "cubic-bezier(0.2, 0.7, 0.3, 1)", fill: "forwards" },
    );
    return () => {
      grow.finished.then(() => {
        dot.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 260, fill: "forwards" }).finished.then(() => dot.remove());
      });
    };
  }

  document.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || reduceMotion.matches) return;
    const found = hostOf(event.target);
    if (!found) return;
    const fade = ripple(found, event.clientX, event.clientY);
    document.addEventListener("pointerup", fade, { once: true });
    document.addEventListener("pointercancel", fade, { once: true });
  });

  // Enter or Space on a focused button ripples from its centre.
  document.addEventListener("keydown", (event) => {
    if ((event.key !== "Enter" && event.key !== " ") || reduceMotion.matches || event.repeat) return;
    const button = event.target instanceof Element ? event.target.closest(BUTTONS) : null;
    if (!button) return;
    const rect = button.getBoundingClientRect();
    ripple({ host: button, top: 0, left: 0 }, rect.left + rect.width / 2, rect.top + rect.height / 2)();
  });
})();
