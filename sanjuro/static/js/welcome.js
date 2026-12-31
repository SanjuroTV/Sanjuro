// Follows what a welcome page waits for: the first scan, with its count while it runs, or a drive. The whole page is loaded again once that
// has changed. A form marked `data-once` is sent once, and its button says that it's busy. Also tells the server the browser's time zone, as `site.js`
// does on the other pages: the setup gives it to a server that has none.
(() => {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (zone) document.cookie = `tz=${encodeURIComponent(zone)}; path=/; max-age=${60 * 60 * 24 * 365}; samesite=lax`;

  const EVERY_MS = 3000;
  const find = (root) => root.querySelector("[data-welcome-live]");

  const look = async () => {
    try {
      const response = await fetch(location.href, { cache: "no-store" });
      const fresh = find(new DOMParser().parseFromString(await response.text(), "text/html"));
      const shown = find(document);
      if (!response.ok && !fresh) throw new Error(response.status);
      if (!fresh || fresh.dataset.welcomeLive !== shown.dataset.welcomeLive) return location.reload();
      const count = shown.querySelector(".welcome-scan span");
      const now = fresh.querySelector(".welcome-scan span")?.textContent;
      if (count && count.textContent !== now) count.textContent = now;
    } catch {
      // The server is busy or restarting: look again next time.
    }
    setTimeout(look, EVERY_MS);
  };

  if (find(document)) setTimeout(look, EVERY_MS);

  document.querySelectorAll("form[data-once]").forEach((form) => {
    const button = form.querySelector('button[type="submit"]');
    const text = button.textContent;
    const busy = (on) => {
      form.toggleAttribute("aria-busy", on);
      button.disabled = on;
      button.textContent = on ? button.dataset.busy || text : text;
    };
    form.addEventListener("submit", () => busy(true));
    addEventListener("pageshow", () => busy(false));
  });
})();
