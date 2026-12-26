// Fields (manage/fields.html): rows drag by their grip, or move with its arrow keys, and each new
// order is saved at once. Add a field's dialog opens with site.js.
(function () {
  const table = document.querySelector("[data-fields-order]");
  const status = document.querySelector("[data-fields-status]");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  if (!table) return;
  const body = table.tBodies[0];
  const rows = () => [...body.rows];
  const order = () => rows().map((row) => row.dataset.id).join(",");
  let saved = order();

  // Moves slide: measure, change the order, then animate each row from where it was.
  function rearrange(change) {
    const before = new Map(rows().map((row) => [row, row.getBoundingClientRect().top]));
    change();
    if (reduceMotion.matches) return;
    for (const [row, top] of before) {
      const dy = top - row.getBoundingClientRect().top;
      if (Math.abs(dy) < 1) continue;
      row.getAnimations().forEach((animation) => animation.cancel());
      row.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 200, easing: "cubic-bezier(0.2, 0.7, 0.3, 1)" });
    }
  }

  function move(row, step) {
    const all = rows();
    const to = all.indexOf(row) + step;
    if (to < 0 || to >= all.length) return false;
    rearrange(() => body.insertBefore(row, step > 0 ? all[to].nextElementSibling : all[to]));
    return true;
  }

  async function save() {
    const now = order();
    if (now === saved) return;
    const data = new FormData();
    data.append("csrf_token", document.querySelector("[data-fields-csrf] [name=csrf_token]").value);
    rows().forEach((row) => data.append("id", row.dataset.id));
    status.textContent = "Saving the order…";
    try {
      const response = await fetch(table.dataset.fieldsOrder, { method: "POST", body: data, credentials: "same-origin" });
      if (response.status === 409) {
        window.location.reload(); // a field was added or deleted elsewhere
        return;
      }
      if (!response.ok) throw new Error(String(response.status));
      saved = now;
      status.textContent = "Order saved.";
    } catch {
      status.textContent = "Couldn’t save the order. Reload the page and try again.";
    }
  }

  // Keyboard: arrow keys on a grip move its row; Home and End to the top and bottom.
  let keyTimer = 0;
  body.addEventListener("keydown", (event) => {
    const grip = event.target.closest(".fl-grip");
    if (!grip) return;
    const row = grip.closest("tr");
    const all = rows();
    const at = all.indexOf(row);
    const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1, Home: -at, End: all.length - 1 - at }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    if (step === 0) return;
    if (Math.abs(step) === 1) move(row, step);
    else rearrange(() => body.insertBefore(row, step > 0 ? null : all[0]));
    grip.focus();
    clearTimeout(keyTimer);
    keyTimer = setTimeout(save, 400); // one save for a run of key presses
  });

  // Dragging: the row follows the pointer; it moves past a neighbour once the pointer crosses
  // that neighbour's middle. Touch and pens use the grip too, so a finger elsewhere scrolls.
  let drag = null;
  body.addEventListener("pointerdown", (event) => {
    const grip = event.target.closest(".fl-grip");
    if (!grip || event.button !== 0) return;
    const row = grip.closest("tr");
    drag = { row, grip, pointer: event.pointerId };
    row.classList.add("is-dragging");
    table.classList.add("is-dragging");
    grip.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  body.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointer) return;
    const all = rows();
    const index = all.indexOf(drag.row);
    const prev = all[index - 1];
    const next = all[index + 1];
    if (prev && event.clientY < prev.getBoundingClientRect().top + prev.offsetHeight / 2) move(drag.row, -1);
    else if (next && event.clientY > next.getBoundingClientRect().top + next.offsetHeight / 2) move(drag.row, 1);
  });
  function endDrag(event) {
    if (!drag || event.pointerId !== drag.pointer) return;
    drag.row.classList.remove("is-dragging");
    table.classList.remove("is-dragging");
    drag = null;
    save();
  }
  body.addEventListener("pointerup", endDrag);
  body.addEventListener("pointercancel", endDrag);
})();
