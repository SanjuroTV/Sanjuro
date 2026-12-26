// A new account's profile name (sign-up, Library → Users → Add account): optional, and empty means the email's user
// part. The placeholder shows that name as the email is typed, and after a short pause the server says whether the
// name the account would get is free (`GET /signup/name`). The hint says so; its hidden part says the name, since
// screen readers don't reliably read a placeholder. The server checks again when the form is sent.
(() => {
  document.querySelectorAll("form[data-name-preview]").forEach((form) => {
    const url = form.dataset.namePreview;
    const email = form.querySelector("[data-np-email]");
    const name = form.querySelector("[data-np-name]");
    const hint = form.querySelector("[data-np-hint]");
    if (!email || !name || !hint) return;
    const usual = hint.textContent;
    let timer = 0;
    let asked = 0;

    const userPart = () => {
      const at = email.value.lastIndexOf("@");
      return at > 0 ? email.value.slice(0, at).trim().split(/\s+/).join(" ") : "";
    };
    function show(text, bad, spoken) {
      hint.replaceChildren();
      if (bad && spoken && text.startsWith(spoken)) {
        const strong = document.createElement("b");
        strong.textContent = spoken;
        hint.append(strong, text.slice(spoken.length));
      } else {
        hint.append(text);
        if (spoken && !bad) {
          const quiet = document.createElement("span");
          quiet.className = "sr-only";
          quiet.textContent = ` Your profile will be ${spoken}.`;
          hint.append(quiet);
        }
      }
      hint.classList.toggle("field-error", bad);
      if (bad) name.setAttribute("aria-invalid", "true");
      else name.removeAttribute("aria-invalid");
    }
    async function check() {
      const wanted = name.value.trim() || userPart();
      if (!wanted) {
        show(usual, false, "");
        return;
      }
      const mine = ++asked;
      try {
        const params = new URLSearchParams({ email: email.value, name: name.value });
        const response = await fetch(`${url}?${params}`, { credentials: "same-origin", headers: { Accept: "application/json" } });
        if (!response.ok || mine !== asked) return;
        const found = await response.json();
        if (found.free) show(usual, false, found.name);
        else show(found.problem, true, found.name);
      } catch (_error) {
        // Offline or refused: the server checks again when the form is sent.
      }
    }
    function changed() {
      name.placeholder = userPart();
      window.clearTimeout(timer);
      timer = window.setTimeout(check, 350);
    }
    email.addEventListener("input", changed);
    name.addEventListener("input", changed);
    if (email.value) changed();
  });
})();
