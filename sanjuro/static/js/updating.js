// While Sanjuro is being updated. `data-updating="here"` (Library → Updates): shows the steps as they go, and leaves for the launcher's page
// once that answers instead. `data-updating="trying"`: the new version is being tried, and this waits until it lets people in.
// It asks with fetch, not by loading the page again, since for a moment nothing answers and a browser would show an error and stop.
(() => {
  const shown = document.querySelector("[data-updating]");
  if (!shown) return;
  // Not `reload`, which could send a form again.
  const goOn = () => location.replace(location.pathname + location.search);

  async function ask() {
    try {
      const answer = await fetch(location.pathname + location.search, { cache: "no-store" });
      const from = answer.headers.get("X-Sanjuro-Launcher");
      if (shown.dataset.updating === "trying") {
        if (from !== "confirming") return goOn();
      } else {
        const now = answer.ok && !answer.redirected && new DOMParser().parseFromString(await answer.text(), "text/html").querySelector("[data-updating]");
        if (!now) return goOn();
        if (now.innerHTML !== shown.innerHTML) shown.innerHTML = now.innerHTML;
      }
    } catch (_error) {
      // Away for a moment.
    }
    setTimeout(ask, 2000);
  }
  setTimeout(ask, 2000);
})();
