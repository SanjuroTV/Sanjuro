// the Overview's Scan panel. While a scan runs, refresh the panel every 2 seconds (just the panel, not the
// page); when the scan ends, reload the page once so the counts, the button and the result line catch up.
// History loads the first time it's opened. Without this script the page reloads itself while scanning.
(function () {
  const POLL_MS = 2000;

  function isFragment(html) {
    return !/<(?:!doctype|html|head|body|link)\b/i.test(html);
  }

  async function fragment(url) {
    const response = await fetch(url, { headers: { Accept: "text/html", "X-Fragment": "1" } });
    const html = (await response.text()).trim();
    if (!response.ok || response.redirected || !html || !isFragment(html)) return null;
    const holder = document.createElement("template");
    holder.innerHTML = html;
    return holder.content;
  }

  let live = document.querySelector("[data-scan-live]");
  if (live && live.dataset.state === "running") {
    let busy = false;
    const timer = setInterval(async () => {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const content = await fragment(live.dataset.src);
        const next = content && content.querySelector("[data-scan-live]");
        if (!next) return;
        if (next.dataset.state !== "running") {
          clearInterval(timer);
          window.location.assign(live.dataset.done || window.location.href);
          return;
        }
        live.replaceWith(next);
        live = next;
      } catch (error) {
        // A dropped request: try again on the next tick.
      } finally {
        busy = false;
      }
    }, POLL_MS);
  }

  const toggle = document.querySelector("[data-scan-history-toggle]");
  const history = document.querySelector("[data-scan-history]");
  const body = history && history.querySelector("[data-scan-history-body]");
  if (toggle && history && body) {
    let loaded = body.childElementCount > 0;
    // CSS animates the height between closed and open (`data-open`).
    function show(open) {
      history.dataset.open = String(open);
      history.inert = !open;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.textContent = open ? "Hide history" : "History";
    }
    toggle.addEventListener("click", async (event) => {
      event.preventDefault();
      if (history.dataset.open === "true") {
        show(false);
        return;
      }
      if (!loaded) {
        try {
          const content = await fragment(history.dataset.src);
          if (!content) return;
          body.replaceChildren(content);
          loaded = true;
        } catch (error) {
          return;
        }
      }
      show(true);
    });
  }

  // Look for new files: each change is saved as it's made, in order, and the status line under it is replaced
  // with the server's, starting "Saved." for a moment. If a save fails, the form posts as it would without this.
  const watchForm = document.querySelector("[data-scan-watch]");
  if (watchForm) {
    let saving = Promise.resolve();
    let fade = null;
    watchForm.addEventListener("change", () => {
      const body = new FormData(watchForm);
      saving = saving.then(async () => {
        let html = null;
        try {
          const response = await fetch(watchForm.action, { method: "POST", body, headers: { "X-Requested-With": "fetch" } });
          html = response.ok && !response.redirected ? (await response.text()).trim() : null;
        } catch (error) {
          html = null;
        }
        if (!html || !isFragment(html)) {
          watchForm.submit();
          return;
        }
        const holder = document.createElement("template");
        holder.innerHTML = html;
        const next = holder.content.querySelector("[data-scan-watch-status]");
        const status = watchForm.querySelector("[data-scan-watch-status]");
        if (!next || !status) return;
        const plain = next.innerHTML;
        next.insertAdjacentHTML("afterbegin", "<b>Saved.</b> ");
        status.replaceWith(next);
        clearTimeout(fade);
        fade = setTimeout(() => { next.innerHTML = plain; }, 3000);
      });
    });
  }
})();
