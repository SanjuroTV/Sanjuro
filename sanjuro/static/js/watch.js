// Resume where the viewer left off, save progress, the "Use this frame" menu, and Up next's further items as the
// list scrolls. The controls are player.js's.
(function () {
  const player = document.getElementById("player");
  if (!player) return;
  const SAVE_EVERY_MS = 10000;
  // Nothing is recorded until this much has played on this page, so opening a video and leaving
  // doesn't put it in Continue watching or move it to the front.
  const RECORD_AFTER_S = 10;
  let lastSaved = 0;
  let played = 0;
  let lastTime = null;

  function resume() {
    // A background tab plays a stand-in clip first (watch.html). Its metadata is not this movie.
    if (player.dataset.src && player.getAttribute("src") !== player.dataset.src) return;
    player.removeEventListener("loadedmetadata", resume);
    // Read now, not at load: Start over (player.js) sets it to 0.
    const at = parseFloat(player.dataset.start || "0");
    if (at > 0 && at < player.duration - 5) player.currentTime = at;
  }
  // The metadata may have arrived before this script ran. The listener stays while the stand-in is playing,
  // and resumes when the movie's own metadata arrives.
  player.addEventListener("loadedmetadata", resume);
  if (player.readyState >= HTMLMediaElement.HAVE_METADATA) resume();

  // The ⋯ menu closes on a click elsewhere or Escape. On a phone it's a sheet over a dimmed page, drawn by the
  // menu itself (::before), so a tap on the dimmed page lands on the menu element: that closes it too.
  const frameMenu = document.querySelector("[data-frame-menu]");
  if (frameMenu) {
    document.addEventListener("click", (event) => {
      if (frameMenu.open && (!frameMenu.contains(event.target) || event.target === frameMenu)) frameMenu.open = false;
    });
    frameMenu.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && frameMenu.open) {
        frameMenu.open = false;
        frameMenu.querySelector("summary").focus();
      }
    });
  }

  // "Use this frame…" (for the video, or for its series) opens the frame picker at the paused moment.
  for (const frameLink of document.querySelectorAll("[data-frame-link]")) {
    frameLink.addEventListener("click", () => {
      const url = new URL(frameLink.href, location.href);
      url.searchParams.set("t", player.currentTime.toFixed(2));
      frameLink.href = url.toString();
    });
  }

  function save() {
    if (!player.currentTime) return;
    const body = new FormData();
    body.append("position", player.currentTime.toFixed(1));
    body.append("csrf_token", player.dataset.csrf);
    // Where it was opened from (a series or a collection), so History and Continue watching reopen it there.
    const context = new URLSearchParams(window.location.search).get("in");
    if (context) body.append("in", context);
    // sendBeacon survives navigating away; fall back to fetch where it's missing.
    if (!(navigator.sendBeacon && navigator.sendBeacon(player.dataset.progressUrl, body))) {
      fetch(player.dataset.progressUrl, { method: "POST", body, credentials: "same-origin", keepalive: true });
    }
    lastSaved = Date.now();
  }

  function saveIfWatched() {
    if (played >= RECORD_AFTER_S) save();
  }

  // Played time counts small steps forward between updates; a seek is a jump, not watching.
  player.addEventListener("timeupdate", () => {
    if (player.dataset.src && player.getAttribute("src") !== player.dataset.src) return;
    const now = player.currentTime;
    if (lastTime !== null && !player.seeking) {
      const step = now - lastTime;
      if (step > 0 && step < 2) played += step;
    }
    lastTime = now;
    if (played >= RECORD_AFTER_S && Date.now() - lastSaved > SAVE_EVERY_MS) save();
  });
  player.addEventListener("seeked", () => {
    lastTime = player.currentTime;
  });
  player.addEventListener("pause", () => {
    // Dragging the bar pauses the video only until it's let go (player.js): the old place isn't worth saving.
    if (player.dataset.scrubbing || !player.paused) return;
    saveIfWatched();
  });
  window.addEventListener("pagehide", saveIfWatched);
  // The end is always recorded, however short the video. What happens next (Up next, autoplay) is player.js's.
  player.addEventListener("ended", save);

})();

// Up next: the page has the first ten; the next 25 load as the end of the list comes near
// (`/watch/<id>/up-next`). Without this script the first ten are all there is.
(function () {
  const list = document.querySelector("[data-up-next][data-more]");
  if (!list || !("IntersectionObserver" in window)) return;
  let cursor = list.dataset.cursor || "";
  let loading = false;

  async function more() {
    if (loading || !cursor) return;
    loading = true;
    try {
      const url = new URL(list.dataset.more, location.href);
      url.searchParams.set("after", cursor);
      const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" }, credentials: "same-origin" });
      if (!response.ok) throw new Error(`${response.status}`);
      list.insertAdjacentHTML("beforeend", await response.text());
      cursor = response.headers.get("X-Next-Cursor") || "";
      watchEnd();
    } catch (error) {
      cursor = "";
    } finally {
      loading = false;
    }
  }

  const observer = new IntersectionObserver((entries) => {
    if (entries.some((entry) => entry.isIntersecting)) more();
  }, { rootMargin: "400px 0px" });

  function watchEnd() {
    observer.disconnect();
    if (cursor && list.lastElementChild) observer.observe(list.lastElementChild);
  }
  watchEnd();
})();
