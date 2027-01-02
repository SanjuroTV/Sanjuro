// The watch page's player: our controls over the video, in place of the browser's (which stay without this script).
// Red progress, previous and next, volume, subtitles drawn by us, speed, Autoplay next, Up next, theater view,
// full screen, keys, touch, and media keys. See docs/plans/2026-11-26-07-37-43-player.md.
(function () {
  const root = document.querySelector("[data-player]");
  if (!root) return;
  const video = root.querySelector("video");
  const page = document.querySelector("main.watch");
  const $ = (selector) => root.querySelector(selector);
  const action = (name) => root.querySelector(`[data-vp="${name}"]`);

  // Ours replace the browser's, iPhones included. iOS turns its own back on by itself (after its full screen,
  // picture in picture or AirPlay, and at times for no visible reason) and they showed through ours, so they're
  // turned off again whenever that happens, except while iOS's full screen player is up: that one is all iOS.
  video.controls = false;
  root.classList.add("ready");
  function keepOursOnly() {
    if (video.controls && !video.webkitDisplayingFullscreen) video.controls = false;
    keepCaptionsOurs();
  }
  new MutationObserver(keepOursOnly).observe(video, { attributes: true, attributeFilter: ["controls"] });
  ["webkitpresentationmodechanged", "webkitbeginfullscreen", "webkitendfullscreen", "enterpictureinpicture",
    "leavepictureinpicture", "play", "pause"].forEach((name) => video.addEventListener(name, keepOursOnly));

  const RATES = [0.75, 1, 1.25, 1.5, 2];
  const UP_NEXT_S = 5;
  const RESTART_S = 3;
  const IDLE_MS = 2500;
  // Intros and credits found on the server (docs/plans/2026-12-07-23-24-06-skip-intro-and-credits.md).
  const CREDITS_COUNT_S = 10;
  const INTRO_TAIL_S = 1;
  const SKIPPED_MS = 5000;
  let skips = {};
  try {
    skips = JSON.parse(root.dataset.skips || "{}") || {};
  } catch (_error) {
    skips = {};
  }
  const intro = skips.intro && Number(skips.intro.end) > Number(skips.intro.start) ? skips.intro : null;
  const creditsAt = skips.credits && Number.isFinite(Number(skips.credits.start)) ? Number(skips.credits.start) : null;

  // Two or more chapters, from the file. One chapter is the same as none: nothing to mark.
  let chapters = [];
  try {
    const parsed = JSON.parse(root.dataset.chapters || "[]");
    if (Array.isArray(parsed) && parsed.length > 1) chapters = parsed;
  } catch (_error) {
    chapters = [];
  }
  function chapterAt(at) {
    let found = null;
    for (const chapter of chapters) {
      if (Number(chapter.start) <= at + 0.05) found = chapter;
      else break;
    }
    return found;
  }
  function markChapter(at) {
    if (!chapters.length) return;
    const current = chapterAt(at);
    const label = $("[data-vp-chapter-label]");
    if (label) label.textContent = current ? current.title : "";
    root.querySelectorAll('[data-vp="chapter"]').forEach((item) => {
      const start = Number(item.dataset.start);
      const on = current && Math.abs(start - Number(current.start)) < 0.001;
      item.setAttribute("aria-checked", on ? "true" : "false");
    });
  }

  // Volume and speed are remembered on this device; Autoplay next and subtitles are the profile's, on the server.
  const STORE_KEY = "sanjuro.player";
  function load() {
    try {
      return JSON.parse(window.localStorage.getItem(STORE_KEY) || "{}") || {};
    } catch (_error) {
      return {};
    }
  }
  const stored = load();
  // Subtitles were once kept here, by label; they're the profile's now (`savePref`) and this video's (`pickTrack`).
  if ("subs" in stored) {
    delete stored.subs;
    try {
      window.localStorage.setItem(STORE_KEY, JSON.stringify(stored));
    } catch (_error) {
      // Blocked storage: nothing to tidy.
    }
  }
  // A preference of the profile's (Autoplay next, Skip intros, subtitles on or off), saved for every device
  // through the one route that saves preferences (`POST /preferences`).
  function savePref(key, on) {
    const body = new FormData();
    body.append("key", key);
    body.append("value", on ? "1" : "0");
    body.append("csrf_token", video.dataset.csrf);
    fetch(root.dataset.prefsUrl, { method: "POST", body, headers: { "X-Fragment": "1" }, credentials: "same-origin" }).catch(() => {});
  }
  function remember(changes) {
    Object.assign(stored, changes);
    try {
      window.localStorage.setItem(STORE_KEY, JSON.stringify(stored));
    } catch (_error) {
      // Private windows and blocked storage: the defaults next time.
    }
  }

  function fmt(seconds) {
    const total = Math.max(0, Math.floor(seconds || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = String(total % 60).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
  }

  // Play and pause.
  const playButton = action("play");
  // Dragging the bar pauses a playing video until it's let go (`holdPlayback`). The player keeps its playing look
  // meanwhile, and watch.js doesn't save that pause as a place watched to (`data-scrubbing`).
  let heldPlaying = false;
  // Where it was, while the page says that the video's file is away: `{ at, play, rate }`. `play`: whether it goes on by itself once that's back.
  let waiting = null;
  function playLater(play) {
    waiting.play = play;
    syncPlay();
  }
  function togglePlay() {
    if (waiting) {
      playLater(!waiting.play);
      return;
    }
    if (heldPlaying) {
      // Paused by key during the drag: stay paused after it.
      dropHold();
      syncPlay();
      return;
    }
    if (video.paused || video.ended) video.play().catch(() => {});
    else video.pause();
  }
  function syncPlay() {
    const playing = waiting ? waiting.play : heldPlaying || (!video.paused && !video.ended);
    root.classList.toggle("playing", playing);
    const label = playing ? "Pause (Space)" : "Play (Space)";
    playButton.setAttribute("aria-label", label);
    playButton.dataset.tip = label;
  }
  video.addEventListener("play", syncPlay);
  video.addEventListener("pause", syncPlay);
  video.addEventListener("ended", syncPlay);
  syncPlay();
  function holdPlayback() {
    if (heldPlaying || video.paused || video.ended) return;
    heldPlaying = true;
    video.dataset.scrubbing = "1";
    video.pause();
  }
  function dropHold() {
    heldPlaying = false;
    delete video.dataset.scrubbing;
  }
  function resumePlayback() {
    if (!heldPlaying) return;
    dropHold();
    video.play().catch(syncPlay);
  }

  // The scrubber: our bar, which follows the pointer, and over it a range input for keys and screen readers.
  const seek = $("[data-vp-seek]");
  const played = $("[data-vp-played]");
  const buffered = $("[data-vp-buffered]");
  const knob = $("[data-vp-knob]");
  const ghost = $("[data-vp-ghost]");
  const bubble = $("[data-vp-bubble]");
  const scrub = $("[data-vp-scrub]");
  const now = $("[data-vp-now]");
  const total = $("[data-vp-total]");
  let scrubbing = false;

  function duration() {
    return Number.isFinite(video.duration) ? video.duration : 0;
  }
  function showTime(at) {
    const length = duration();
    const share = length ? Math.min(100, (at / length) * 100) : 0;
    played.style.width = `${share}%`;
    knob.style.left = `${share}%`;
    now.textContent = fmt(at);
    seek.setAttribute("aria-valuetext", `${fmt(at)} of ${fmt(length)}`);
    markChapter(at);
  }
  // A background tab's stand-in clip (watch.html) has its own length. Ignore it.
  function isMovie() {
    return !video.dataset.src || video.getAttribute("src") === video.dataset.src;
  }
  function syncDuration() {
    if (!isMovie()) return;
    seek.max = String(duration());
    if (duration()) total.textContent = fmt(duration());
  }
  function syncBuffered() {
    const length = duration();
    if (!length) return;
    let end = 0;
    for (let i = 0; i < video.buffered.length; i++) {
      if (video.buffered.start(i) <= video.currentTime + 0.5) end = Math.max(end, video.buffered.end(i));
    }
    buffered.style.width = `${Math.min(100, (end / length) * 100)}%`;
  }
  video.addEventListener("loadedmetadata", syncDuration);
  video.addEventListener("durationchange", syncDuration);
  video.addEventListener("progress", syncBuffered);
  video.addEventListener("timeupdate", () => {
    if (!scrubbing) {
      seek.value = String(video.currentTime);
      showTime(video.currentTime);
    }
    syncBuffered();
    followUpNext();
  });
  // Only a person moves the sliders: a pointer held on one, or one with focus (keys and screen readers focus
  // it). Firefox's session restore puts back a slider's value from the last time it was touched and fires
  // `input`, which would seek the video back there instead of where it resumes (and save that place).
  // `autocomplete="off"` should stop it saving them at all; this covers anything else that fires `input`.
  let held = null;
  for (const slider of root.querySelectorAll('input[type="range"]')) {
    slider.addEventListener("pointerdown", () => {
      held = slider;
    });
  }
  for (const type of ["pointerup", "pointercancel"]) {
    window.addEventListener(type, () => {
      held = null;
    });
  }
  function moved(slider) {
    return held === slider || document.activeElement === slider;
  }

  // Small frames of the video from an enabled plugin, shown while seeking, kept as sheets of frames (`data-previews`).
  // One shows above the time where the pointer is over the bar; while the bar is dragged, the same frame covers the
  // picture, and the video moves only when the bar is let go.
  let previews = null;
  try {
    previews = JSON.parse(root.dataset.previews || "null");
  } catch {
    previews = null;
  }
  if (previews && !(previews.count > 0 && previews.width > 0 && previews.height > 0 && (previews.sheets || []).length)) previews = null;
  const frame = $("[data-vp-frame]");
  const cover = $("[data-vp-cover]");
  const coverFrame = $("[data-vp-cover-frame]");
  // In a small player (a phone) frames are drawn at most this wide, from the same sheets.
  const SMALL_PLAYER = 600;
  const SMALL_FRAME = 160;
  let pointerType = "mouse";

  // Draw the frame `at` seconds in on `el`, `width` px wide, by showing its part of its sheet.
  function drawFrame(el, at, width) {
    const per = previews.columns * previews.rows;
    const index = Math.min(previews.count - 1, Math.max(0, Math.round(at / previews.every)));
    const sheet = previews.sheets[Math.min(previews.sheets.length - 1, Math.floor(index / per))];
    const cell = index % per;
    const column = cell % previews.columns;
    const row = Math.floor(cell / previews.columns);
    const height = (width * previews.height) / previews.width;
    el.style.width = `${width}px`;
    el.style.height = `${height}px`;
    el.style.backgroundImage = `url("${sheet}")`;
    el.style.backgroundSize = `${previews.columns * width}px ${previews.rows * height}px`;
    el.style.backgroundPosition = `${-column * width}px ${-row * height}px`;
  }
  function frameWidth() {
    const player = root.clientWidth;
    const most = player < SMALL_PLAYER ? SMALL_FRAME : previews.width;
    return Math.round(Math.min(previews.width, most, player * 0.45));
  }
  // The bubble follows the pointer but stays inside the player's edges.
  function placeBubble(share) {
    const bar = scrub.getBoundingClientRect();
    const box = root.getBoundingClientRect();
    const half = bubble.offsetWidth / 2;
    const least = half + 6 - (bar.left - box.left);
    const most = box.right - bar.left - half - 6;
    bubble.style.left = `${Math.max(least, Math.min(most, share * bar.width))}px`;
  }
  function showBubble(share) {
    ghost.style.width = `${share * 100}%`;
    const at = share * duration();
    const chapter = chapterAt(at);
    raiseChapter(chapter);
    const title = $("[data-vp-bubble-title]");
    const time = $("[data-vp-bubble-time]");
    if (title) {
      title.hidden = !chapter;
      title.textContent = chapter ? chapter.title : "";
    }
    if (time) time.textContent = fmt(at);
    else bubble.textContent = fmt(at);
    if (previews && frame) {
      frame.hidden = false;
      bubble.classList.add("has-frame");
      // A paused player's big play button would sit over the frame.
      root.classList.add("previewing");
      drawFrame(frame, at, frameWidth());
    }
    bubble.hidden = !duration();
    if (!bubble.hidden) placeBubble(share);
  }
  function hideBubble() {
    bubble.hidden = true;
    root.classList.remove("previewing");
    ghost.style.width = "0";
    raiseChapter(null);
  }
  function showCover(at) {
    if (!previews || !cover || !coverFrame) return;
    const box = root.getBoundingClientRect();
    const aspect = previews.width / previews.height;
    let width = box.width;
    if (width / aspect > box.height) width = box.height * aspect;
    drawFrame(coverFrame, at, width);
    cover.hidden = false;
  }
  // Where the pointer was let go, to tell whether it's still over the bar.
  let lastPoint = null;
  function outsideBar(point) {
    const bar = scrub.getBoundingClientRect();
    return point.x < bar.left || point.x > bar.right || point.y < bar.top || point.y > bar.bottom;
  }
  // Where a drag puts the video. One that will play on stops just short of the end: playing from the very end
  // starts over, and the last moment played ends the video as usual (Up next).
  function dragTo(at) {
    video.currentTime = heldPlaying ? Math.max(0, Math.min(at, duration() - 0.1)) : at;
  }
  // Let go: the bar follows the video again, and the video moves to where the bar was left and plays on if it was
  // playing. A finger's frame goes with it, and so does a mouse's when the pointer is no longer over the bar.
  function letGo() {
    scrubbing = false;
    if (pointerType !== "mouse" || (lastPoint && outsideBar(lastPoint))) hideBubble();
    if (cover && !cover.hidden) {
      cover.hidden = true;
      dragTo(Number(seek.value));
    }
    resumePlayback();
  }

  // Dragging is followed here, not by the range input (it takes no pointer, app.css): a browser's own slider gives up
  // when a finger first moves up or down, and the page scrolls instead. The bar takes the finger wherever it goes
  // until it's let go.
  let dragPointer = null;
  function pointed(event) {
    const bar = scrub.getBoundingClientRect();
    return Math.min(1, Math.max(0, (event.clientX - bar.left) / bar.width));
  }
  function dragBar(event) {
    const part = pointed(event);
    const at = part * duration();
    if (scrubbing && Number(seek.value) === at) return;
    scrubbing = true;
    seek.value = String(at);
    showTime(at);
    showBubble(part);
    holdPlayback();
    if (previews) showCover(at);
    else dragTo(at);
  }
  scrub.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || dragPointer !== null || !duration()) return;
    pointerType = event.pointerType || "mouse";
    dragPointer = event.pointerId;
    scrub.setPointerCapture(dragPointer);
    root.classList.add("scrubbing");
    dragBar(event);
  });
  scrub.addEventListener("pointermove", (event) => {
    if (dragPointer === null) showBubble(pointed(event));
    else if (event.pointerId === dragPointer) dragBar(event);
  });
  for (const type of ["pointerup", "pointercancel"]) {
    window.addEventListener(type, (event) => {
      if (event.pointerId !== dragPointer) return;
      dragPointer = null;
      root.classList.remove("scrubbing");
      lastPoint = { x: event.clientX, y: event.clientY };
      letGo();
    }, true);
  }
  // Keys and screen readers move the range input itself.
  seek.addEventListener("input", () => {
    if (!moved(seek)) {
      seek.value = String(video.currentTime);
      return;
    }
    scrubbing = true;
    video.currentTime = Number(seek.value);
    showTime(video.currentTime);
  });
  seek.addEventListener("change", () => {
    if (dragPointer === null) scrubbing = false;
  });
  scrub.addEventListener("pointerleave", () => {
    if (cover && !cover.hidden) return;
    hideBubble();
  });
  if (video.readyState >= 1) syncDuration();

  // The bar is cut into its chapters: a mask over the whole track, with a gap before each chapter's start, so what's
  // played, buffered and skipped is cut alike (`.vp-track.cut`). The chapter under the pointer is thicker.
  const track = $(".vp-track");
  function movieLength() {
    return (isMovie() && duration()) || Number(root.dataset.length) || 0;
  }
  function share(at) {
    return `${Math.min(100, (at / movieLength()) * 100)}%`;
  }
  function cutTrack() {
    if (!chapters.length || !movieLength()) return;
    const stops = [];
    for (const chapter of chapters) {
      const start = Number(chapter.start);
      if (!(start > 0) || start >= movieLength()) continue;
      const at = share(start);
      stops.push(`#000 calc(${at} - var(--vp-gap))`, `transparent calc(${at} - var(--vp-gap))`, `transparent ${at}`, `#000 ${at}`);
    }
    if (!stops.length) return;
    track.style.setProperty("--vp-cuts", `linear-gradient(to right, #000 0, ${stops.join(", ")}, #000 100%)`);
    track.classList.add("cut");
  }
  function raiseChapter(chapter) {
    if (!track.classList.contains("cut")) return;
    if (!chapter) {
      track.style.removeProperty("--vp-raised");
      return;
    }
    const next = chapters[chapters.indexOf(chapter) + 1];
    const from = share(Number(chapter.start));
    const to = next ? `calc(${share(Number(next.start))} - var(--vp-gap))` : "100%";
    track.style.setProperty("--vp-raised", `linear-gradient(to right, transparent ${from}, #000 ${from}, #000 ${to}, transparent ${to})`);
  }
  video.addEventListener("loadedmetadata", cutTrack);
  cutTrack();
  markChapter(video.currentTime);

  function seekBy(seconds) {
    video.currentTime = Math.min(duration() || Infinity, Math.max(0, video.currentTime + seconds));
    showTime(video.currentTime);
    reveal();
  }

  // Volume.
  const volume = $("[data-vp-volume]");
  const muteButton = action("mute");
  function syncVolume() {
    const silent = video.muted || video.volume === 0;
    root.classList.toggle("muted", silent);
    volume.value = String(silent ? 0 : video.volume);
    volume.setAttribute("aria-valuetext", `${Math.round((silent ? 0 : video.volume) * 100)}%`);
    const label = silent ? "Unmute (M)" : "Mute (M)";
    muteButton.setAttribute("aria-label", label);
    muteButton.dataset.tip = label;
  }
  if (typeof stored.volume === "number") video.volume = Math.min(1, Math.max(0, stored.volume));
  if (stored.muted) video.muted = true;
  video.addEventListener("volumechange", () => {
    syncVolume();
    remember({ volume: video.volume, muted: video.muted });
  });
  volume.addEventListener("input", () => {
    if (!moved(volume)) {
      syncVolume();
      return;
    }
    video.volume = Number(volume.value);
    video.muted = video.volume === 0;
  });
  function toggleMute() {
    if (video.muted || video.volume === 0) {
      video.muted = false;
      if (video.volume === 0) video.volume = 0.5;
    } else {
      video.muted = true;
    }
  }
  function nudgeVolume(step) {
    video.muted = false;
    video.volume = Math.min(1, Math.max(0, Math.round((video.volume + step) * 100) / 100));
    reveal();
  }
  syncVolume();

  // Previous: back to the start once a few seconds in, like a music player; else the item before.
  const previousUrl = root.dataset.prevUrl;
  const nextLink = $("[data-vp-next-link]");
  function previous() {
    if (video.currentTime > RESTART_S || !previousUrl) {
      video.currentTime = 0;
      reveal();
    } else {
      window.location.href = previousUrl;
    }
  }
  function next() {
    if (nextLink) window.location.href = nextLink.href;
  }

  // Up next: over the last few seconds, then on to the next item unless cancelled or Autoplay next is off.
  const upNext = $("[data-vp-upnext]");
  const countdown = $("[data-vp-countdown]");
  const ring = $("[data-vp-ring]");
  let autoplay = root.dataset.autoplay === "1";
  let cancelled = false;
  const cancelLabel = $("[data-vp-cancel-label]");
  let leaving = false;
  // From the credits' start (when they're known and something follows), Up next opens and counts down
  // CREDITS_COUNT_S; Cancel becomes Watch credits. Otherwise it opens for the last UP_NEXT_S seconds.
  function inCredits() {
    const length = duration();
    return creditsAt !== null && length > 0 && creditsAt < length - UP_NEXT_S && video.currentTime >= creditsAt;
  }
  function followUpNext() {
    if (!upNext) return;
    const length = duration();
    const credits = inCredits();
    const span = credits ? CREDITS_COUNT_S : UP_NEXT_S;
    const left = credits ? Math.min(length - video.currentTime, creditsAt + CREDITS_COUNT_S - video.currentTime)
      : length - video.currentTime;
    const showing = !cancelled && length > UP_NEXT_S * 2 && (credits || left <= UP_NEXT_S);
    upNext.hidden = !showing && !(video.ended && !cancelled);
    root.classList.toggle("up-next", !upNext.hidden);
    const counting = autoplay && showing && !video.ended;
    countdown.textContent = counting ? ` in ${Math.max(1, Math.ceil(left))}` : "";
    ring.style.strokeDashoffset = counting ? String(100 - (Math.max(0, left) / span) * 100) : "100";
    ring.parentElement.classList.toggle("on", counting);
    if (cancelLabel) cancelLabel.textContent = credits ? "Watch credits" : "Cancel";
    if (credits && counting && left <= 0 && nextLink && !leaving && !scrubbing) {
      leaving = true;
      window.location.href = nextLink.href;
    }
  }
  video.addEventListener("seeked", () => {
    const before = creditsAt === null || video.currentTime < creditsAt;
    if (before && duration() - video.currentTime > UP_NEXT_S) cancelled = false;
    followUpNext();
  });
  video.addEventListener("ended", () => {
    if (nextLink && autoplay && !cancelled) {
      window.location.href = nextLink.href;
      return;
    }
    followUpNext();
    reveal();
  });

  // Settings: speed, subtitles, Autoplay next.
  const menu = $("[data-vp-menu]");
  const menuButton = action("menu");
  function openPanel(name) {
    menu.querySelectorAll("[data-vp-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.vpPanel !== name;
    });
    const first = menu.querySelector(`[data-vp-panel="${name}"] button`);
    if (first && menu.contains(document.activeElement)) first.focus();
  }
  function setMenu(open) {
    menu.hidden = !open;
    menuButton.setAttribute("aria-expanded", open ? "true" : "false");
    menuButton.classList.toggle("open", open);
    if (open) openPanel("main");
    reveal();
  }

  function setRate(rate) {
    video.playbackRate = rate;
    remember({ rate });
    menu.querySelectorAll('[data-vp="speed"]').forEach((item) => {
      item.setAttribute("aria-checked", Number(item.dataset.rate) === rate ? "true" : "false");
    });
    const chosen = menu.querySelector(`[data-vp="speed"][data-rate="${rate}"] span`);
    $("[data-vp-speed-label]").textContent = chosen ? chosen.textContent : `${rate}×`;
  }
  function stepRate(direction) {
    const at = RATES.indexOf(video.playbackRate);
    const index = Math.min(RATES.length - 1, Math.max(0, (at < 0 ? 1 : at) + direction));
    setRate(RATES[index]);
    reveal();
  }
  setRate(RATES.includes(stored.rate) ? stored.rate : 1);

  const sideSwitch = document.querySelector("[data-autoplay-form]");
  if (sideSwitch) {
    sideSwitch.addEventListener("submit", (event) => {
      event.preventDefault();
      setAutoplay(!autoplay, true);
    });
  }
  function setAutoplay(on, save) {
    autoplay = on;
    root.dataset.autoplay = on ? "1" : "0";
    const row = action("autoplay");
    row.setAttribute("aria-checked", on ? "true" : "false");
    row.querySelector(".vp-switch").classList.toggle("on", on);
    // The same switch beside Up next (a form the page can post without this script).
    if (sideSwitch) {
      const button = sideSwitch.querySelector("button");
      button.classList.toggle("on", on);
      button.setAttribute("aria-checked", on ? "true" : "false");
      sideSwitch.querySelector('[name="value"]').value = on ? "0" : "1";
    }
    followUpNext();
    if (save) savePref("core.autoplay_next", on);
  }
  setAutoplay(autoplay, false);

  // Skip intro: a button while the intro plays, or skipped by itself for someone who chose that (the profile's
  // switch in the menu). Skipped by itself once per page: Watch it, or seeking back into it, plays it.
  const skipButton = action("skip-intro");
  const skipped = $("[data-vp-skipped]");
  const skipRow = action("skip-intros");
  let skipIntros = root.dataset.skipIntros === "1";
  let skippedOnce = false;
  let skippedTimer = 0;
  function inIntro(at) {
    return Boolean(intro) && at >= Number(intro.start) && at < Number(intro.end) - INTRO_TAIL_S;
  }
  function skipIntro() {
    if (!intro) return;
    video.currentTime = Number(intro.end);
    seek.value = String(video.currentTime);
    showTime(video.currentTime);
    if (video.paused) video.play().catch(() => {});
    if (skipButton) skipButton.hidden = true;
  }
  function followIntro() {
    if (!skipButton || !isMovie()) return;
    const at = video.currentTime;
    if (inIntro(at) && skipIntros && !skippedOnce && !video.paused) {
      skippedOnce = true;
      skipIntro();
      skipped.hidden = false;
      window.clearTimeout(skippedTimer);
      skippedTimer = window.setTimeout(() => {
        skipped.hidden = true;
      }, SKIPPED_MS);
      return;
    }
    skipButton.hidden = !inIntro(at);
  }
  function watchIntro() {
    if (!intro) return;
    skipped.hidden = true;
    video.currentTime = Number(intro.start);
    seek.value = String(video.currentTime);
    showTime(video.currentTime);
    followIntro();
  }
  video.addEventListener("timeupdate", followIntro);
  video.addEventListener("seeked", followIntro);
  video.addEventListener("play", followIntro);
  function setSkipIntros(on, save) {
    skipIntros = on;
    if (skipRow) {
      skipRow.setAttribute("aria-checked", on ? "true" : "false");
      skipRow.querySelector(".vp-switch").classList.toggle("on", on);
    }
    if (save) savePref("core.skip_intros", on);
  }
  setSkipIntros(skipIntros, false);

  // Subtitles: the browser loads the tracks; we draw the cues, so they sit above our bar.
  const subsBox = $("[data-vp-subs]");
  // The page's tracks are `metadata` (watch.html), so the browser never paints them over ours.
  const trackEls = Array.from(video.querySelectorAll("track"));
  const tracks = trackEls.map((el) => el.track);
  // Subtitles made on the server say so above their first few lines (the <track> carries data-auto).
  const autoTracks = trackEls.map((el) => el.dataset.auto === "1");
  const AUTO_NOTICE_CUES = 3;
  let autoCues = 0;
  let lastCue = null;
  const ccButton = action("cc");
  let shownTrack = -1;
  let lastTrack = 0;
  function drawCues() {
    subsBox.replaceChildren();
    const track = tracks[shownTrack];
    if (!track || !track.activeCues) return;
    const cues = Array.from(track.activeCues);
    if (autoTracks[shownTrack] && cues.length && cues[0] !== lastCue) {
      lastCue = cues[0];
      autoCues += 1;
    }
    if (autoTracks[shownTrack] && cues.length && autoCues <= AUTO_NOTICE_CUES) {
      const tag = document.createElement("small");
      tag.className = "vp-subs-auto";
      tag.textContent = "Auto-generated captions";
      subsBox.append(tag);
    }
    for (const cue of cues) {
      const line = document.createElement("span");
      if (typeof cue.getCueAsHTML === "function") line.append(cue.getCueAsHTML());
      else line.textContent = cue.text;
      subsBox.append(line);
    }
  }
  // The system's own full screen and picture in picture are the video alone, with captions only if it paints
  // them: there the chosen track becomes `subtitles` and "showing", and a choice made in the system's menu is
  // taken as ours. Back on the page, it's `metadata` and "hidden" again, which still delivers cues for us.
  let systemCaptions = false;
  function keepCaptionsOurs() {
    const mode = video.webkitPresentationMode;
    const system = Boolean(video.webkitDisplayingFullscreen) || mode === "fullscreen" || mode === "picture-in-picture" || document.pictureInPictureElement === video;
    if (system && systemCaptions) {
      const picked = tracks.findIndex((track) => track.mode === "showing");
      if (picked !== shownTrack) pickTrack(picked);
      return;
    }
    systemCaptions = system;
    trackEls.forEach((el, i) => {
      const kind = system ? "subtitles" : "metadata";
      if (el.kind !== kind) el.kind = kind;
      const next = i === shownTrack ? (system ? "showing" : "hidden") : "disabled";
      if (el.track.mode !== next) el.track.mode = next;
    });
  }
  video.textTracks.addEventListener("change", keepCaptionsOurs);
  function setTrack(index) {
    if (index !== shownTrack) {
      autoCues = 0;
      lastCue = null;
    }
    shownTrack = index;
    if (index >= 0) lastTrack = index;
    tracks.forEach((track, i) => {
      track.oncuechange = i === index ? drawCues : null;
    });
    keepCaptionsOurs();
    drawCues();
    menu.querySelectorAll('[data-vp="subs"]').forEach((item) => {
      item.setAttribute("aria-checked", Number(item.dataset.track) === index ? "true" : "false");
    });
    const label = $("[data-vp-subs-label]");
    if (label) label.textContent = index >= 0 ? tracks[index].label || "On" : "Off";
    if (ccButton) {
      ccButton.classList.toggle("on", index >= 0);
      ccButton.setAttribute("aria-pressed", index >= 0 ? "true" : "false");
    }
  }
  // Which track is the profile's (docs/plans/2026-12-11-18-35-04-profile-preferences.md). The server picks the one
  // a video starts with (`data-start-subtitle`: none while subtitles are off, or when nothing is in the default
  // language). A language picked in the panel is for this video: kept in the tab's session, so a reload keeps it,
  // until another video opens. CC, `c` and Off turn subtitles on or off, and that is saved for the profile.
  const VIEWING_KEY = "sanjuro.viewing";
  const trackNames = trackEls.map((el) => el.dataset.name || "");
  function viewing() {
    try {
      return JSON.parse(window.sessionStorage.getItem(VIEWING_KEY) || "null") || {};
    } catch (_error) {
      return {};
    }
  }
  function keepViewing(subtitle) {
    try {
      window.sessionStorage.setItem(VIEWING_KEY, JSON.stringify({ video: root.dataset.video, subtitle }));
    } catch (_error) {
      // Blocked storage: a reload starts from the preferences.
    }
  }
  // A language from the panel, or from the system's own menu: this video only.
  function pickTrack(index) {
    setTrack(index);
    keepViewing(index >= 0 ? trackNames[index] : "off");
  }
  // CC, `c` and the panel's Off: on or off, saved for the profile. On shows this video's track, else the default
  // language's, else the video's first.
  function setSubtitles(on) {
    pickTrack(on ? lastTrack : -1);
    savePref("core.subtitles", on);
  }
  function toggleSubtitles() {
    if (tracks.length) setSubtitles(shownTrack < 0);
  }
  if (tracks.length) {
    const named = (name) => (name ? trackNames.indexOf(name) : -1);
    const defaultTrack = named(root.dataset.defaultSubtitle);
    const startTrack = named(root.dataset.startSubtitle);
    if (defaultTrack >= 0) lastTrack = defaultTrack;
    const kept = viewing();
    let wanted = startTrack;
    if (kept.video === root.dataset.video && kept.subtitle) {
      const keptTrack = named(kept.subtitle);
      if (kept.subtitle === "off") wanted = -1;
      else if (keptTrack >= 0) wanted = keptTrack;
    } else {
      keepViewing(undefined);
    }
    setTrack(wanted);
  }

  // Theater view: the player runs the width of the window; the choice is a cookie the page reads.
  const theaterButton = action("theater");
  function toggleTheater() {
    const on = !page.classList.contains("theater");
    page.classList.toggle("theater", on);
    document.cookie = on
      ? `watch_view=theater; path=/; max-age=${60 * 60 * 24 * 365}; samesite=lax`
      : "watch_view=; path=/; max-age=0; samesite=lax";
    theaterButton.setAttribute("aria-pressed", on ? "true" : "false");
    reveal();
  }

  // Full screen: the whole player, so our controls come along. iPhones can only do the video itself.
  const fullButton = action("full");
  function toggleFull() {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else if (root.requestFullscreen) {
      root.requestFullscreen().catch(() => {});
    } else if (video.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();
    }
  }
  document.addEventListener("fullscreenchange", () => {
    const full = document.fullscreenElement === root;
    root.classList.toggle("full", full);
    const label = full ? "Exit full screen (F)" : "Full screen (F)";
    fullButton.setAttribute("aria-label", label);
    fullButton.dataset.tip = label;
    reveal();
  });

  // An iPhone's full screen is its own player. Coming back, iOS tends to turn the video's controls on again,
  // and they'd show under ours.
  video.addEventListener("webkitendfullscreen", () => {
    video.controls = false;
    syncPlay();
    reveal();
  });

  // AirPlay (Safari): the button shows while the device finds a receiver, and is lit while playing on one.
  // The receiver fetches the file itself, without our cookie: the page's address carries a key (`?k=`).
  const airplayButton = action("airplay");
  if (airplayButton && window.WebKitPlaybackTargetAvailabilityEvent && video.webkitShowPlaybackTargetPicker) {
    video.addEventListener("webkitplaybacktargetavailabilitychanged", (event) => {
      airplayButton.hidden = event.availability !== "available";
    });
    video.addEventListener("webkitcurrentplaybacktargetiswirelesschanged", () => {
      const wireless = Boolean(video.webkitCurrentPlaybackTargetIsWireless);
      airplayButton.classList.toggle("on", wireless);
      airplayButton.setAttribute("aria-pressed", wireless ? "true" : "false");
    });
  }
  function showAirplay() {
    if (video.webkitShowPlaybackTargetPicker) video.webkitShowPlaybackTargetPicker();
  }

  // Picture in picture, where the browser has it (SHOW_PIP in _player.html). Our button replaces the browser's
  // own toggle (Firefox draws one over the video on hover): `disablePictureInPicture` hides that toggle, and
  // is lifted only for the moment ours asks, since it also blocks the request.
  const pipButton = action("pip");
  const canPip = Boolean(document.pictureInPictureEnabled && video.requestPictureInPicture);
  if (pipButton && !canPip) pipButton.hidden = true;
  if (pipButton && canPip) video.disablePictureInPicture = true;
  video.addEventListener("leavepictureinpicture", () => {
    if (pipButton && canPip) video.disablePictureInPicture = true;
  });
  function togglePip() {
    if (!canPip || !pipButton) return;
    if (document.pictureInPictureElement) {
      document.exitPictureInPicture().catch(() => {});
      return;
    }
    video.disablePictureInPicture = false;
    video.requestPictureInPicture().catch(() => {
      video.disablePictureInPicture = true;
    });
  }

  // Shortcuts (?).
  const keysPanel = $("[data-vp-keys]");
  function setKeys(open) {
    keysPanel.hidden = !open;
    if (open) keysPanel.querySelector("button").focus();
    reveal();
  }

  // The bar hides while playing once the pointer rests, and comes back on any movement, tap or key.
  let idleTimer = 0;
  // A touch screen keeps :hover on the last thing tapped, so only a real pointer's hover holds the bar.
  const hovers = window.matchMedia("(hover: hover)");
  function busy() {
    return waiting || scrubbing || !menu.hidden || !keysPanel.hidden || (hovers.matches && root.querySelector(".vp-controls:hover"));
  }
  function reveal() {
    root.classList.remove("idle");
    window.clearTimeout(idleTimer);
    idleTimer = window.setTimeout(() => {
      if (root.classList.contains("playing") && !busy()) root.classList.add("idle");
    }, IDLE_MS);
  }
  function rest() {
    window.clearTimeout(idleTimer);
    if (root.classList.contains("playing") && !busy()) root.classList.add("idle");
  }
  root.addEventListener("pointermove", (event) => {
    if (event.pointerType === "mouse") reveal();
  });
  root.addEventListener("pointerleave", (event) => {
    if (event.pointerType === "mouse") rest();
  });
  root.addEventListener("focusin", reveal);
  video.addEventListener("play", reveal);
  video.addEventListener("pause", reveal);

  // Mouse: click plays or pauses, double-click goes full screen. Touch: while the bar is hidden a tap only brings
  // it back; once it shows, a tap plays or pauses. A double tap, hidden or not, on the left or right third skips 10
  // seconds, in the middle goes full screen. Playing starts in the click itself: iOS only lets a video start with
  // sound inside the tap's own events. Pausing waits out the double tap. The bar and the title let taps through to
  // the video except on their controls (app.css).
  let lastTap = 0;
  let tapTimer = 0;
  let lastPointer = "mouse";
  let tappedHidden = false;
  video.addEventListener("pointerdown", (event) => {
    lastPointer = event.pointerType || "mouse";
    tappedHidden = root.classList.contains("idle");
  });
  video.addEventListener("pointerup", (event) => {
    if (event.pointerType === "mouse") return;
    if (video.paused || video.ended) return; // the click plays it
    const rect = video.getBoundingClientRect();
    const third = (event.clientX - rect.left) / rect.width;
    const time = Date.now();
    if (time - lastTap < 300) {
      window.clearTimeout(tapTimer);
      lastTap = 0;
      if (third < 1 / 3) seekBy(-10);
      else if (third > 2 / 3) seekBy(10);
      else toggleFull();
      return;
    }
    lastTap = time;
    if (tappedHidden) {
      reveal();
      return;
    }
    tapTimer = window.setTimeout(() => {
      if (!video.paused && !video.ended) video.pause();
    }, 300);
  });
  // The tap that brings the bar back ends there: its click would land on whichever control has just appeared under
  // the finger.
  video.addEventListener("touchend", (event) => {
    if (tappedHidden && event.cancelable) event.preventDefault();
  }, { passive: false });
  video.addEventListener("click", () => {
    if (lastPointer === "mouse" || video.paused || video.ended) togglePlay();
  });
  video.addEventListener("dblclick", () => {
    if (lastPointer !== "mouse") return;
    toggleFull(); // its two clicks have already played and paused, so the state is as it was
  });

  // Buttons.
  root.addEventListener("click", (event) => {
    const button = event.target.closest("[data-vp]");
    if (!button || !root.contains(button)) {
      if (!menu.hidden && !event.target.closest("[data-vp-menu]")) setMenu(false);
      return;
    }
    const name = button.dataset.vp;
    if (name !== "menu" && name !== "panel" && !button.closest("[data-vp-menu]")) setMenu(false);
    switch (name) {
      case "play": togglePlay(); break;
      case "prev": previous(); break;
      case "next": next(); break;
      case "mute": toggleMute(); break;
      case "cc": toggleSubtitles(); break;
      case "menu": setMenu(menu.hidden); break;
      case "panel": openPanel(button.dataset.panel); break;
      case "speed": setRate(Number(button.dataset.rate)); openPanel("main"); break;
      case "subs": {
        const index = Number(button.dataset.track);
        if (index < 0) setSubtitles(false);
        else pickTrack(index);
        openPanel("main");
        break;
      }
      case "chapter": {
        const at = Number(button.dataset.start);
        if (Number.isFinite(at)) {
          video.currentTime = at;
          seek.value = String(at);
          showTime(at);
        }
        openPanel("main");
        reveal();
        break;
      }
      case "autoplay": setAutoplay(!autoplay, true); break;
      case "skip-intros": setSkipIntros(!skipIntros, true); break;
      case "skip-intro": skipIntro(); break;
      case "watch-intro": watchIntro(); break;
      case "theater": toggleTheater(); break;
      case "full": toggleFull(); break;
      case "pip": togglePip(); break;
      case "airplay": showAirplay(); break;
      case "keys": setKeys(false); break;
      case "cancel-next": cancelled = true; followUpNext(); break;
    }
  });
  document.addEventListener("click", (event) => {
    if (!menu.hidden && !root.contains(event.target)) setMenu(false);
  });
  window.addEventListener("pagehide", () => {
    if (!menu.hidden) setMenu(false);
    if (!keysPanel.hidden) keysPanel.hidden = true;
  });

  // Keys: anywhere on the page but a text field, and never with Ctrl, ⌘ or Alt.
  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target instanceof Element ? event.target : document.body;
    if (target.closest("textarea, select, [contenteditable]")) return;
    if (target.matches("input:not([type=range])")) return;
    const key = event.key;
    if (key === "Escape") {
      if (!keysPanel.hidden) setKeys(false);
      else if (!menu.hidden) setMenu(false);
      return;
    }
    // Space on a focused button or link presses it.
    if (key === " " && target.closest("button, a, summary")) return;
    const handled = {
      " ": togglePlay,
      k: togglePlay,
      K: togglePlay,
      ArrowLeft: () => seekBy(-5),
      ArrowRight: () => seekBy(5),
      j: () => seekBy(-10),
      J: () => seekBy(-10),
      l: () => seekBy(10),
      L: () => seekBy(10),
      ArrowUp: () => nudgeVolume(0.05),
      ArrowDown: () => nudgeVolume(-0.05),
      m: toggleMute,
      M: toggleMute,
      P: previous,
      N: next,
      c: toggleSubtitles,
      C: toggleSubtitles,
      "<": () => stepRate(-1),
      ">": () => stepRate(1),
      f: toggleFull,
      F: toggleFull,
      t: toggleTheater,
      T: toggleTheater,
      "?": () => setKeys(keysPanel.hidden),
    };
    if (skipButton) handled.s = handled.S = () => !skipButton.hidden && skipIntro();
    if (pipButton) handled.i = handled.I = togglePip;
    let run = handled[key];
    if ((key === "P" || key === "N") && !event.shiftKey) run = null;
    if (/^[0-9]$/.test(key)) run = () => { video.currentTime = (duration() * Number(key)) / 10; reveal(); };
    if (!run) return;
    event.preventDefault();
    run();
  });

  // The video's file can go away while it plays: its drive is unplugged, or a network folder drops out. Browsers play on with what they have,
  // then stop, each in its own way: Firefox reports an error while it's still playing, Safari never does. So what's watched is whether the picture
  // moves. When it stops, the server is asked why (`/watch/<id>/away`). While the file is away the page says so, and once it's back the video goes
  // on from the same place (docs/plans/2027-01-01-15-30-00-drive-comes-back.md).
  const WATCH_MS = 1000;
  const STILL_MS = 2000;
  const LOOK_MS = 4000;
  const SILENT_MS = 10000;
  const awayNote = $("[data-vp-away]");
  let placeSeen = -1;
  let movedAt = Date.now();
  let heardAt = 0;
  let lookedAt = 0;
  let loadedAt = 0;
  let cannotPlay = false;
  // Chrome pauses a video that fails. That's not someone pressing Pause, so it still goes on afterwards.
  let wasPlaying = false;
  let pausedByError = false;
  video.addEventListener("error", () => {
    window.setTimeout(() => { pausedByError = wasPlaying && video.paused; }, 100);
  });
  video.addEventListener("progress", () => { heardAt = Date.now(); });
  window.setInterval(() => {
    if (waiting) {
      look();
      return;
    }
    if (!video.error) {
      wasPlaying = !video.paused;
      pausedByError = false;
    }
    const resting = video.ended || (video.paused && !video.error && !video.seeking);
    if (!isMovie() || cannotPlay || resting || video.currentTime !== placeSeen) {
      placeSeen = video.currentTime;
      movedAt = Date.now();
    } else if (Date.now() - movedAt >= STILL_MS) look();
  }, WATCH_MS);
  // In a background tab, only a video that goes on by itself is asked about: someone may be listening to it.
  document.addEventListener("visibilitychange", () => waiting && look());
  async function look() {
    if (Date.now() - lookedAt < LOOK_MS || (document.hidden && waiting && !waiting.play)) return;
    lookedAt = Date.now();
    let status = 0;
    let note = "";
    try {
      const response = await fetch(root.dataset.awayUrl, { cache: "no-store", credentials: "same-origin" });
      if (!response.redirected) status = response.status;
      if (status === 200) note = await response.text();
    } catch (_error) {
      // The server is busy or restarting: look again next time.
    }
    if (status === 200) {
      awayNote.innerHTML = note;
      if (!waiting) waitForIt();
    } else if (status === 204) {
      if (waiting) {
        goOn();
      } else if (video.error && Date.now() - loadedAt < SILENT_MS) {
        cannotPlay = true; // the file is there, and loading it again didn't help
      } else if (video.currentTime === placeSeen && (video.error || Date.now() - Math.max(movedAt, heardAt) > SILENT_MS)) {
        // A slow connection is left alone for as long as anything comes in.
        waiting = place();
        goOn();
      }
    }
  }
  function place() {
    const at = video.readyState || video.currentTime ? video.currentTime : parseFloat(video.dataset.start || "0");
    return { at, play: !video.paused || pausedByError, rate: video.playbackRate };
  }
  // Without its address, so no browser keeps asking for the file: Safari asks hundreds of times a second.
  function waitForIt() {
    waiting = place();
    root.classList.add("away"); // first, so that nothing puts the address back (watch.html)
    awayNote.hidden = false;
    setMenu(false);
    video.autoplay = false;
    video.pause(); // watch.js saves the place
    video.removeAttribute("src");
    video.load();
    syncPlay();
    reveal();
  }
  function goOn() {
    const { at, play, rate } = waiting;
    waiting = null;
    awayNote.hidden = true;
    root.classList.remove("away");
    loadedAt = movedAt = Date.now();
    video.autoplay = false;
    video.addEventListener("loadedmetadata", () => {
      if (at > 0) video.currentTime = at;
      video.playbackRate = rate;
    }, { once: true });
    video.src = video.dataset.src;
    video.load();
    if (play) video.play().catch(syncPlay);
    syncPlay();
  }

  // Media keys, headphones and lock screens.
  if ("mediaSession" in navigator) {
    try {
      navigator.mediaSession.metadata = new window.MediaMetadata({
        title: root.dataset.title || document.title,
        artist: root.dataset.series || "",
        artwork: video.poster ? [{ src: video.poster, sizes: "480x270", type: "image/jpeg" }] : [],
      });
      const handlers = {
        play: () => (waiting ? playLater(true) : video.play()),
        pause: () => (waiting ? playLater(false) : video.pause()),
        previoustrack: previous,
        nexttrack: nextLink ? next : null,
        seekbackward: (details) => seekBy(-(details.seekOffset || 10)),
        seekforward: (details) => seekBy(details.seekOffset || 10),
        seekto: (details) => { video.currentTime = details.seekTime; },
      };
      for (const [name, handler] of Object.entries(handlers)) {
        try {
          navigator.mediaSession.setActionHandler(name, handler);
        } catch (_error) {
          // Not every browser knows every action.
        }
      }
    } catch (_error) {
      // No Media Session here.
    }
  }

  reveal();
})();
