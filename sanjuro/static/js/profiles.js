// Profiles (browse/profiles.html, browse/_profiles.html): Manage profiles selects a mode on the picker. The pencils,
// Add profile and the button's selected state are CSS; this only flips the class, and which control a tile is.
// Choosing a picture in the edit dialog opens Position the picture. There it can be dragged (mouse, touch or the
// arrow keys) and zoomed (the slider, or pinching); Use picture draws the square at 512 px and puts it in the form
// in place of the chosen file, so the server gets a square. Without this script the file goes as chosen and the
// server keeps its middle square, and Manage profiles is a link between the two addresses.
(() => {
  const root = document.querySelector(".pf");
  const mode = root?.querySelector("[data-pf-mode]");
  if (mode) {
    const reach = (el, on) => {
      if (on) {
        el.removeAttribute("tabindex");
        el.removeAttribute("aria-hidden");
      } else {
        el.tabIndex = -1;
        el.setAttribute("aria-hidden", "true");
      }
    };
    mode.addEventListener("click", (event) => {
      event.preventDefault();
      const on = root.classList.toggle("is-managing");
      mode.setAttribute("aria-pressed", on ? "true" : "false");
      mode.href = on ? mode.dataset.picker : mode.dataset.manage;
      history.replaceState(null, "", on ? mode.dataset.manage : mode.dataset.picker);
      root.querySelectorAll("[data-pf-pick]").forEach((el) => reach(el, !on));
      root.querySelectorAll("[data-pf-edit]").forEach((el) => reach(el, on));
    });
  }

  const SIZE = 512;
  const dialog = document.querySelector("[data-pf-crop-dialog]");
  if (!dialog) return;
  const box = dialog.querySelector("[data-pf-crop]");
  const frame = box.querySelector(".pf-crop-frame");
  const img = dialog.querySelector("[data-pf-crop-img]");
  const zoom = dialog.querySelector("[data-pf-zoom]");
  const previews = dialog.querySelectorAll("[data-pf-crop-prev]");
  let input = null; // the file input being cropped for
  let url = null;
  let x = 0, y = 0; // the picture's center, as fractions of its size, from the frame's center
  const pointers = new Map();
  let start = null;

  function sizes() {
    const side = frame.clientWidth;
    const ratio = img.naturalWidth / img.naturalHeight || 1;
    // At zoom 1 the picture just covers the square.
    const cover = ratio >= 1 ? { w: side * ratio, h: side } : { w: side, h: side / ratio };
    const z = Number(zoom.value);
    return { side, w: cover.w * z, h: cover.h * z };
  }

  function clamp(s) {
    const maxX = (s.w - s.side) / 2 / s.w;
    const maxY = (s.h - s.side) / 2 / s.h;
    x = Math.max(-maxX, Math.min(maxX, x));
    y = Math.max(-maxY, Math.min(maxY, y));
  }

  // The square's top-left corner and side, in the picture's own pixels.
  function crop(s) {
    const scale = img.naturalWidth / s.w;
    const left = ((s.w - s.side) / 2 - x * s.w) * scale;
    const top = ((s.h - s.side) / 2 - y * s.h) * scale;
    return { left, top, side: s.side * scale };
  }

  function draw() {
    const s = sizes();
    if (!s.side || !img.naturalWidth) return;
    clamp(s);
    img.style.width = `${s.w}px`;
    img.style.height = `${s.h}px`;
    img.style.transform = `translate(${box.clientWidth / 2 - s.w / 2 + x * s.w}px, ${box.clientHeight / 2 - s.h / 2 + y * s.h}px)`;
    const c = crop(s);
    previews.forEach((canvas) => {
      const ctx = canvas.getContext("2d");
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, c.left, c.top, c.side, c.side, 0, 0, canvas.width, canvas.height);
    });
  }

  function close(keep) {
    if (!keep && input) input.value = "";
    dialog.close();
    if (url) URL.revokeObjectURL(url);
    url = null;
    input = null;
  }

  document.addEventListener("change", (event) => {
    const field = event.target.closest("[data-profile-form] [data-pf-file]");
    if (field && field.files.length && !field.dataset.cropped) {
      const file = field.files[0];
      if (!/^image\//.test(file.type)) return; // the server says what's wrong with it
      input = field;
      url = URL.createObjectURL(file);
      x = 0; y = 0; zoom.value = "1";
      img.onload = () => { dialog.showModal(); requestAnimationFrame(draw); };
      img.onerror = () => { URL.revokeObjectURL(url); url = null; input = null; }; // not one the browser reads
      img.src = url;
      return;
    }
    const form = event.target.closest("[data-profile-form]");
    if (form && event.target.name === "color") {
      form.querySelector("[data-pf-preview]").style.setProperty("--av", event.target.value);
    }
  });

  document.addEventListener("input", (event) => {
    const form = event.target.closest("[data-profile-form]");
    if (!form || !event.target.matches("[data-pf-name]")) return;
    const preview = form.querySelector("[data-pf-preview]");
    if (!preview.querySelector("img")) preview.textContent = (event.target.value.trim()[0] || "?").toUpperCase();
  });

  dialog.querySelector("[data-pf-crop-cancel]").addEventListener("click", () => close(false));
  dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(false); });

  dialog.querySelector("[data-pf-crop-use]").addEventListener("click", () => {
    const s = sizes();
    clamp(s);
    const c = crop(s);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = SIZE;
    canvas.getContext("2d").drawImage(img, c.left, c.top, c.side, c.side, 0, 0, SIZE, SIZE);
    const field = input;
    canvas.toBlob((blob) => {
      if (!blob || !field) return close(false);
      const files = new DataTransfer();
      files.items.add(new File([blob], "picture.jpg", { type: "image/jpeg" }));
      field.dataset.cropped = "1";
      field.files = files.files;
      delete field.dataset.cropped;
      const form = field.closest("[data-profile-form]");
      const preview = form.querySelector("[data-pf-preview]");
      const shown = document.createElement("img");
      shown.className = "pf-pic";
      shown.alt = "";
      shown.src = canvas.toDataURL("image/jpeg", 0.8);
      preview.replaceChildren(shown);
      preview.classList.add("has-pic");
      form.querySelector("[data-pf-colors]")?.setAttribute("hidden", "");
      close(true);
    }, "image/jpeg", 0.92);
  });

  // Dragging with one pointer, pinching with two.
  box.addEventListener("pointerdown", (event) => {
    box.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    start = { x, y, zoom: Number(zoom.value), points: new Map(pointers) };
  });
  box.addEventListener("pointermove", (event) => {
    if (!pointers.has(event.pointerId) || !start) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const s = sizes();
    if (pointers.size === 1 && start.points.size === 1) {
      const [from] = start.points.values();
      x = start.x + (event.clientX - from.x) / s.w;
      y = start.y + (event.clientY - from.y) / s.h;
    } else if (pointers.size === 2 && start.points.size === 2) {
      const gap = (points) => { const [a, b] = [...points.values()]; return Math.hypot(a.x - b.x, a.y - b.y) || 1; };
      zoom.value = String(Math.max(Number(zoom.min), Math.min(Number(zoom.max), start.zoom * (gap(pointers) / gap(start.points)))));
    }
    draw();
  });
  const lift = (event) => {
    pointers.delete(event.pointerId);
    start = { x, y, zoom: Number(zoom.value), points: new Map(pointers) };
  };
  box.addEventListener("pointerup", lift);
  box.addEventListener("pointercancel", lift);
  box.addEventListener("keydown", (event) => {
    const step = event.shiftKey ? 0.05 : 0.01;
    const move = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[event.key];
    if (!move) return;
    event.preventDefault();
    x += move[0];
    y += move[1];
    draw();
  });
  zoom.addEventListener("input", draw);
  addEventListener("resize", () => { if (dialog.open) draw(); });
})();
