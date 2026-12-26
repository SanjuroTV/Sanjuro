// Arrange rows. The form works without this script (position numbers and arrows that post it).
// With it: rows drag by the grip (or move with its arrow keys), the arrows and position numbers hide
// (CSS, on `.is-enhanced`), and leaving with unsaved changes asks first.
(function () {
  const form = document.querySelector("[data-arrange]");
  if (!form) return;
  const list = form.querySelector("[data-arrange-list]");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let dirty = false;
  form.classList.add("is-enhanced");
  form.querySelectorAll(".arrange-grip").forEach((grip) => (grip.hidden = false));

  const rows = () => [...list.children];

  function renumber() {
    rows().forEach((row, index, all) => {
      row.querySelector('input[type="number"]').value = index + 1;
      row.querySelector('[value^="up:"]').disabled = index === 0;
      row.querySelector('[value^="down:"]').disabled = index === all.length - 1;
    });
  }

  // Moves slide: measure, change the order, then animate each row from where it was.
  function rearrange(change) {
    const before = new Map(rows().map((row) => [row, row.getBoundingClientRect().top]));
    change();
    dirty = true;
    renumber();
    if (reduceMotion.matches) return;
    for (const [row, top] of before) {
      const dy = top - row.getBoundingClientRect().top;
      if (Math.abs(dy) < 1) continue;
      row.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 200, easing: "cubic-bezier(0.2, 0.7, 0.3, 1)" });
    }
  }

  function move(row, step) {
    const all = rows();
    const to = all.indexOf(row) + step;
    if (to < 0 || to >= all.length) return;
    rearrange(() => list.insertBefore(row, step > 0 ? all[to].nextElementSibling : all[to]));
  }

  form.addEventListener("click", (event) => {
    const button = event.target.closest(".arrange-move");
    if (!button) return;
    event.preventDefault();
    move(button.closest(".arrange-row"), button.value.startsWith("up:") ? -1 : 1);
    button.focus();
  });

  form.addEventListener("change", (event) => {
    if (event.target.name === "shown") {
      event.target.closest(".arrange-row").classList.toggle("is-off", !event.target.checked);
      dirty = true;
    }
  });

  list.addEventListener("keydown", (event) => {
    const grip = event.target.closest(".arrange-grip");
    if (!grip) return;
    const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    move(grip.closest(".arrange-row"), step);
    grip.focus();
  });

  // Dragging: the row follows the pointer; it moves past a neighbour once the pointer crosses that neighbour's middle.
  let drag = null;
  list.addEventListener("pointerdown", (event) => {
    const grip = event.target.closest(".arrange-grip");
    if (!grip || event.button !== 0) return;
    const row = grip.closest(".arrange-row");
    drag = { row, pointer: event.pointerId, y: event.clientY, offset: 0 };
    row.classList.add("is-dragging");
    grip.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  list.addEventListener("pointermove", (event) => {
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
    drag = null;
  }
  list.addEventListener("pointerup", endDrag);
  list.addEventListener("pointercancel", endDrag);

  form.addEventListener("submit", () => (dirty = false));
  window.addEventListener("beforeunload", (event) => {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
  if (form.querySelector(".arrange-unsaved")) dirty = true;
})();
