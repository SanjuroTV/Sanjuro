// Something the page is about isn't connected (`data-away`, the address that says so, and answers 204 once it's back). A video's page then shows its
// player. Overview's notice goes. Nothing is asked while the tab is in the background.
(function () {
  const EVERY_MS = 4000;
  document.querySelectorAll("[data-away]").forEach((notice) => {
    let timer = 0;
    async function look() {
      window.clearTimeout(timer);
      if (document.hidden) return;
      try {
        const response = await fetch(notice.dataset.away, { cache: "no-store", credentials: "same-origin" });
        if (response.status === 204) {
          document.removeEventListener("visibilitychange", look);
          if (!notice.dataset.video) return notice.remove();
          // The page that's loaded then waits for Play (watch.html).
          try {
            sessionStorage.setItem("sanjuro.away", notice.dataset.video);
          } catch (_error) {
            // Blocked storage: it starts by itself.
          }
          return location.reload();
        }
      } catch (_error) {
        // The server is busy or restarting: look again next time.
      }
      window.clearTimeout(timer);
      timer = window.setTimeout(look, EVERY_MS);
    }
    document.addEventListener("visibilitychange", look);
    timer = window.setTimeout(look, EVERY_MS);
  });
})();
