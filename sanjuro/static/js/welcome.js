// Follows the first scan on the welcome pages: its count while it runs, and the whole page once it has ended.
(() => {
  const EVERY_MS = 3000;
  const find = (root) => root.querySelector("[data-welcome-live]");

  const look = async () => {
    try {
      const response = await fetch(location.href, { cache: "no-store" });
      const fresh = find(new DOMParser().parseFromString(await response.text(), "text/html"));
      const shown = find(document);
      if (!response.ok) throw new Error(response.status);
      if (!fresh || fresh.dataset.welcomeLive !== shown.dataset.welcomeLive) return location.reload();
      const count = shown.querySelector(".welcome-scan span");
      const now = fresh.querySelector(".welcome-scan span").textContent;
      if (count.textContent !== now) count.textContent = now;
    } catch {
      // The server is busy or restarting: look again next time.
    }
    setTimeout(look, EVERY_MS);
  };

  if (find(document)) setTimeout(look, EVERY_MS);
})();
