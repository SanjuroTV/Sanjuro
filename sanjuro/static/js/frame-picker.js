// Choose a frame: every frame comes from the server (`/frame/<video>?t=&w=`), so the
// picture shown is the one that will be saved, whatever the browser can play.
(() => {
  const root = document.querySelector("[data-picker]");
  if (!root) return;
  const form = root.querySelector("[data-picker-form]");
  const stage = root.querySelector("[data-stage]");
  const frame = root.querySelector("[data-frame]");
  const win = root.querySelector("[data-window]");
  const loading = root.querySelector("[data-loading]");
  const scrub = root.querySelector("[data-scrub]");
  const timeInput = root.querySelector("[data-time]");
  const trim = root.querySelector("[data-trim]");
  const trimRow = root.querySelector("[data-trim-row]");
  const dragHint = root.querySelector("[data-drag-hint]");
  const strip = root.querySelector("[data-strip]");
  const rangeLabel = root.querySelector("[data-range]");
  const field = (name) => form.querySelector(`[data-field="${name}"]`);

  const FRAME_URL = root.dataset.frameUrl;
  const duration = parseFloat(root.dataset.duration) || 0;
  const ASPECT = { still: 16 / 9, poster: 2 / 3 };
  const STRIP = 12;
  const ZOOM = 6;
  const state = {
    t: parseFloat(root.dataset.start) || 0,
    fps: 24,
    box: null, // the picture inside black bars, as [x, y, w, h] fractions
    crop: { x: 0.5, y: 0.5 },
    range: [0, duration],
    aspect: 16 / 9, // the frame's, known once one loads
  };

  const shape = () => (form.querySelector("[data-shape]:checked") || form.querySelector("[data-shape]")).value;
  const frameUrl = (t, width) => `${FRAME_URL}${FRAME_URL.includes("?") ? "&" : "?"}t=${t.toFixed(3)}&w=${width}`;
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

  function clock(seconds, precise = true) {
    const s = Math.max(0, seconds);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    const ss = precise ? sec.toFixed(2).padStart(5, "0") : String(Math.floor(sec)).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
  }

  function parseClock(text) {
    const parts = text.trim().split(":").map((p) => parseFloat(p));
    if (!parts.length || parts.some((p) => Number.isNaN(p))) return null;
    return parts.reduce((total, part) => total * 60 + part, 0);
  }

  // The crop window, as fractions of the frame.
  function geometry() {
    const a = ASPECT[shape()];
    const A = state.aspect;
    const [x, y, w, h] = trim.checked && state.box ? state.box : [0, 0, 1, 1];
    let wh = h;
    let ww = (wh * a) / A;
    if (ww > w) {
      ww = w;
      wh = (ww * A) / a;
    }
    return {
      left: x + state.crop.x * (w - ww),
      top: y + state.crop.y * (h - wh),
      width: ww,
      height: wh,
      freeX: w - ww,
      freeY: h - wh,
    };
  }

  function paintPreview(el, g) {
    let { left, top, width, height } = g;
    if (el.dataset.preview === "wide") {
      // The featured header shows the still's middle band.
      const band = (width * state.aspect) / 2.55;
      top += (height - band) / 2;
      height = band;
    }
    el.style.backgroundImage = frame.currentSrc ? `url("${frame.currentSrc}")` : "";
    el.style.backgroundSize = `${100 / width}% ${100 / height}%`;
    el.style.backgroundPosition = `${width < 1 ? (left / (1 - width)) * 100 : 0}% ${height < 1 ? (top / (1 - height)) * 100 : 0}%`;
  }

  function renderCrop() {
    const g = geometry();
    Object.assign(win.style, {
      left: `${g.left * 100}%`,
      top: `${g.top * 100}%`,
      width: `${g.width * 100}%`,
      height: `${g.height * 100}%`,
    });
    const movable = g.freeX > 0.001 || g.freeY > 0.001;
    win.classList.toggle("is-whole", g.width > 0.999 && g.height > 0.999);
    dragHint.hidden = !movable;
    for (const [key, value] of Object.entries({ x: g.left, y: g.top, w: g.width, h: g.height })) {
      field(key).value = value.toFixed(6);
    }
    root.querySelectorAll("[data-preview]").forEach((el) => paintPreview(el, g));
    const current = shape();
    root.querySelectorAll("[data-for]").forEach((el) => { el.hidden = el.dataset.for !== current; });
  }

  let loadTimer = null;
  function loadFrame(delay = 0) {
    clearTimeout(loadTimer);
    loadTimer = setTimeout(() => {
      const url = frameUrl(state.t, 1280);
      if (frame.getAttribute("src") === url) return;
      loading.hidden = false;
      frame.src = url;
    }, delay);
  }

  frame.addEventListener("load", () => {
    loading.hidden = true;
    if (frame.naturalWidth && frame.naturalHeight) state.aspect = frame.naturalWidth / frame.naturalHeight;
    renderCrop();
  });
  frame.addEventListener("error", () => { loading.hidden = true; });

  function markStrip() {
    const step = (state.range[1] - state.range[0]) / STRIP;
    strip.querySelectorAll("button").forEach((button) => {
      const t = parseFloat(button.dataset.t);
      button.setAttribute("aria-current", String(Math.abs(t - state.t) <= step / 2));
    });
  }

  function buildStrip() {
    const [a, b] = state.range;
    const step = (b - a) / STRIP;
    strip.innerHTML = "";
    for (let i = 0; i < STRIP; i += 1) {
      const t = Math.round((a + step * (i + 0.5)) * 10) / 10;
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.t = String(t);
      button.innerHTML = `<img alt="" loading="lazy"><span></span>`;
      button.querySelector("img").src = frameUrl(t, 320);
      button.querySelector("span").textContent = clock(t, step < 10);
      button.addEventListener("click", () => setTime(t));
      button.addEventListener("dblclick", () => zoom("in"));
      li.append(button);
      strip.append(li);
    }
    rangeLabel.textContent = `${clock(a, false)} – ${clock(b, false)}`;
    root.querySelector('[data-zoom="out"]').disabled = a <= 0 && b >= duration;
    root.querySelector('[data-zoom="in"]').disabled = (b - a) / ZOOM < 1;
    markStrip();
  }

  function zoom(direction) {
    const span = state.range[1] - state.range[0];
    const next = direction === "in" ? span / ZOOM : Math.min(duration, span * ZOOM);
    if (direction === "in" && next < 1) return;
    let a = clamp(state.t - next / 2, 0, Math.max(0, duration - next));
    if (direction === "out" && next >= duration) a = 0;
    state.range = [a, a + next];
    buildStrip();
  }

  function setTime(t, { delay = 0, fromScrub = false } = {}) {
    state.t = clamp(Math.round(t * 1000) / 1000, 0, duration || t);
    field("t").value = state.t.toFixed(3);
    if (!fromScrub) scrub.value = String(state.t);
    if (document.activeElement !== timeInput) timeInput.value = clock(state.t);
    if (state.t < state.range[0] || state.t > state.range[1]) {
      const span = state.range[1] - state.range[0];
      const a = clamp(state.t - span / 2, 0, Math.max(0, duration - span));
      state.range = [a, a + span];
      buildStrip();
    } else {
      markStrip();
    }
    loadFrame(delay);
  }

  // Scrubbing loads frames as the handle rests, not for every pixel it passes.
  scrub.addEventListener("input", () => setTime(parseFloat(scrub.value), { delay: 150, fromScrub: true }));
  scrub.addEventListener("change", () => setTime(parseFloat(scrub.value), { fromScrub: true }));
  timeInput.addEventListener("change", () => {
    const t = parseClock(timeInput.value);
    if (t !== null) setTime(t);
    timeInput.value = clock(state.t);
  });
  timeInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); timeInput.blur(); }
  });
  root.querySelectorAll("[data-seconds]").forEach((b) => b.addEventListener("click", () => setTime(state.t + parseFloat(b.dataset.seconds))));
  root.querySelectorAll("[data-frames]").forEach((b) => b.addEventListener("click", () => setTime(state.t + parseFloat(b.dataset.frames) / state.fps)));
  root.querySelectorAll("[data-zoom]").forEach((b) => b.addEventListener("click", () => zoom(b.dataset.zoom)));
  form.querySelectorAll("[data-shape]").forEach((input) => input.addEventListener("change", renderCrop));
  trim.addEventListener("change", renderCrop);

  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, select, textarea, [data-window]") || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      setTime(state.t + (e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? 10 : 1));
    } else if (e.key === "," || e.key === ".") {
      setTime(state.t + (e.key === "," ? -1 : 1) / state.fps);
    }
  });

  // Move the crop: drag it, click where it should go, or use the arrow keys on it.
  let drag = null;
  function centreOn(e) {
    const g = geometry();
    const r = stage.getBoundingClientRect();
    const fx = (e.clientX - r.left) / r.width;
    const fy = (e.clientY - r.top) / r.height;
    const [x, y] = trim.checked && state.box ? state.box : [0, 0];
    if (g.freeX > 0) state.crop.x = clamp((fx - g.width / 2 - x) / g.freeX, 0, 1);
    if (g.freeY > 0) state.crop.y = clamp((fy - g.height / 2 - y) / g.freeY, 0, 1);
  }
  stage.addEventListener("pointerdown", (e) => {
    const g = geometry();
    if (g.freeX <= 0.001 && g.freeY <= 0.001) return;
    if (e.target !== win) centreOn(e);
    const r = stage.getBoundingClientRect();
    drag = { x: e.clientX, y: e.clientY, crop: { ...state.crop }, spanX: r.width * g.freeX, spanY: r.height * g.freeY };
    stage.setPointerCapture(e.pointerId);
    renderCrop();
    e.preventDefault();
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    if (drag.spanX > 0) state.crop.x = clamp(drag.crop.x + (e.clientX - drag.x) / drag.spanX, 0, 1);
    if (drag.spanY > 0) state.crop.y = clamp(drag.crop.y + (e.clientY - drag.y) / drag.spanY, 0, 1);
    renderCrop();
  });
  const endDrag = () => { drag = null; };
  stage.addEventListener("pointerup", endDrag);
  stage.addEventListener("pointercancel", endDrag);
  win.addEventListener("keydown", (e) => {
    const step = e.shiftKey ? 0.1 : 0.02;
    const moves = { ArrowLeft: ["x", -step], ArrowRight: ["x", step], ArrowUp: ["y", -step], ArrowDown: ["y", step] };
    if (!moves[e.key]) return;
    const [axis, delta] = moves[e.key];
    state.crop[axis] = clamp(state.crop[axis] + delta, 0, 1);
    renderCrop();
    e.preventDefault();
  });

  form.addEventListener("submit", () => {
    renderCrop();
    const save = form.querySelector("[data-save]");
    save.disabled = true;
    save.textContent = "Saving…";
  });

  // Black bars and the frame rate take a moment to find; the picker works without them.
  fetch(root.dataset.infoUrl, { credentials: "same-origin" })
    .then((r) => (r.ok ? r.json() : {}))
    .then((info) => {
      if (info.fps) state.fps = info.fps;
      if (info.box) {
        state.box = info.box;
        trimRow.hidden = false;
        renderCrop();
      }
    })
    .catch(() => {});

  timeInput.value = clock(state.t);
  scrub.value = String(state.t);
  field("t").value = state.t.toFixed(3);
  buildStrip();
  loadFrame();
  renderCrop();
})();
