// The theme, while a page is open. The server draws each page in the profile's (web/theme.py); on System
// (`data-follow-system`) a change to the device's setting shows at once. Picking one on the Preferences page shows
// it at once too: autosave.js saves it.
(function () {
  const root = document.documentElement;
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const follow = () => {
    if (dark.matches) root.dataset.theme = "dark";
    else delete root.dataset.theme;
  };
  document.addEventListener("change", (event) => {
    const picked = event.target;
    if (picked.name !== "core.theme" || !picked.checked) return;
    root.toggleAttribute("data-follow-system", picked.value === "system");
    if (picked.value === "system") follow();
    else root.dataset.theme = picked.value;
  });
  dark.addEventListener("change", () => {
    if (root.hasAttribute("data-follow-system")) follow();
  });
})();
