// While Sanjuro is being updated. `data-updating="here"` (Library → Updates): shows the steps as they go, to the end. While Sanjuro is
// away the launcher answers instead, and the page shows the step it came with for that (`template[data-while]`). It leaves for the
// launcher's page only when something went wrong, which that page explains. `data-updating="trying"`: the new version is being tried, and
// this waits until it lets people in.
// It asks with fetch, not by loading the page again, since for a moment nothing answers and a browser would show an error and stop.
(() => {
  const shown = document.querySelector("[data-updating]");
  if (!shown) return;
  let latest = document;
  // Not `reload`, which could send a form again.
  const goOn = () => location.replace(location.pathname + location.search);
  const show = (html) => {
    if (html !== shown.innerHTML) shown.innerHTML = html;
  };

  async function ask() {
    try {
      // `X-Launcher`: only the launcher's card, not its whole page.
      const answer = await fetch(location.pathname + location.search, { cache: "no-store", headers: { "X-Launcher": "card" } });
      const from = answer.headers.get("X-Sanjuro-Launcher");
      if (shown.dataset.updating === "trying") {
        if (from !== "confirming") return goOn();
      } else {
        const said = new DOMParser().parseFromString(await answer.text(), "text/html");
        if (from) {
          const step = latest.querySelector(`template[data-while="${from === "confirming" ? "confirming" : "switching"}"]`);
          // `.head`: the launcher's words for a problem.
          if (!step || (from !== "confirming" && said.querySelector(".head"))) return goOn();
          show(step.innerHTML);
        } else {
          const now = answer.ok && !answer.redirected && said.querySelector("[data-updating]");
          if (!now) return goOn();
          latest = said;
          show(now.innerHTML);
        }
      }
    } catch (_error) {
      // Away for a moment.
    }
    setTimeout(ask, 2000);
  }
  setTimeout(ask, 2000);
})();
