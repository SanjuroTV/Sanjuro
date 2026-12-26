// Settings forms that save themselves: a form marked `data-autosave` (the core's and plugins' settings, which have
// no scripts of their own). docs/plans/2026-12-09-23-34-48-plugins-manager.md, "Saving as you go".
//
// - A switch, checkbox, radio or select saves when it changes; a text field when it's left or Enter is pressed,
//   never per keystroke. The whole form is posted, as its Save button would, with `X-Autosave: 1`, and the server
//   answers `{errors: {field: why}, fields: {field: value}}` (`web.util.saved`): what's valid is saved, a refused
//   field keeps what was typed and says why under it, and `fields` replaces what the server stores differently.
// - A button that does something else (`name` other than `action=save`: Test, Add, Queue everything…) posts the
//   form as before; it saves too. A control inside `data-autosave-ignore` neither saves nor is sent.
// - The status sits beside the page's title: Saving… (after 400 ms), Saved (for 3 s), "N changes not saved" (a
//   button to the first), or "Couldn't save · Try again" (tried once more after 5 s).
// - Saves are `keepalive`, so one started as the page is left still arrives; a field typed in and not yet left is
//   sent as the page goes. Leaving with a refused field, or after a save failed, asks first.
(() => {
  const TEXT = /^(text|search|email|url|tel|number|password|time|date|)$/;

  document.querySelectorAll("form[data-autosave]").forEach((form) => {
    const head = form.closest("main")?.querySelector(".lib-head, .adm-head");
    const status = document.createElement("p");
    status.className = "autosave-status";
    status.setAttribute("role", "status");
    status.hidden = true;
    head?.append(status);

    const refused = new Map(); // field name → why
    const typed = new Set(); // text fields changed since they were last sent
    let running = false;
    let again = false;
    let failed = false;
    let leaving = false;
    let slow, fade, retry;

    const ignored = (el) => !el.name || el.closest("[data-autosave-ignore]") || el.type === "submit";
    const field = (name) => {
      const found = form.elements.namedItem(name);
      return found instanceof RadioNodeList ? found[0] : found;
    };

    function body() {
      const data = new FormData(form);
      form.querySelectorAll("[data-autosave-ignore] [name], [data-autosave-ignore][name]").forEach((el) => data.delete(el.name));
      return data;
    }

    function post(keepalive = true) {
      // `form.action` would be a field named "action", if the form has one.
      return fetch(form.getAttribute("action") || location.href, {
        method: "POST",
        body: body(),
        headers: { "X-Autosave": "1", Accept: "application/json" },
        credentials: "same-origin",
        keepalive,
      });
    }

    async function save() {
      if (running) {
        again = true;
        return;
      }
      running = true;
      failed = false;
      clearTimeout(retry);
      typed.clear();
      clearTimeout(slow);
      slow = setTimeout(() => show("saving"), 400);
      try {
        const response = await post();
        if (!response.ok) throw new Error(response.status);
        const answer = await response.json();
        mark(answer.errors || {});
        Object.entries(answer.fields || {}).forEach(([name, value]) => {
          const el = field(name);
          if (el && !typed.has(name) && "value" in el) el.value = value;
        });
      } catch (_error) {
        failed = true;
      }
      clearTimeout(slow);
      running = false;
      if (again) {
        again = false;
        save();
        return;
      }
      show(failed ? "failed" : refused.size ? "refused" : "saved");
      if (failed) retry = setTimeout(save, 5000);
    }

    function mark(errors) {
      for (const name of refused.keys()) {
        if (!(name in errors)) {
          const el = field(name);
          el?.removeAttribute("aria-invalid");
          document.getElementById(`autosave-${form.getAttribute("id") || "f"}-${name}`)?.remove();
          if (el) el.setAttribute("aria-describedby", (el.getAttribute("aria-describedby") || "").split(" ").filter((id) => id && !id.startsWith("autosave-")).join(" "));
        }
      }
      refused.clear();
      Object.entries(errors).forEach(([name, why]) => {
        refused.set(name, why);
        const el = field(name);
        if (!el) return;
        const id = `autosave-${form.getAttribute("id") || "f"}-${name}`;
        let note = document.getElementById(id);
        if (!note) {
          note = document.createElement("p");
          note.id = id;
          note.className = "autosave-error";
          el.insertAdjacentElement("afterend", note);
          el.setAttribute("aria-describedby", `${id} ${el.getAttribute("aria-describedby") || ""}`.trim());
        }
        note.textContent = why;
        el.setAttribute("aria-invalid", "true");
      });
    }

    function show(state) {
      clearTimeout(fade);
      status.dataset.state = state;
      status.hidden = false;
      if (state === "saving") {
        status.textContent = "Saving…";
      } else if (state === "saved") {
        status.textContent = "Saved";
        fade = setTimeout(() => {
          status.hidden = true;
        }, 3000);
      } else if (state === "refused") {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = `${refused.size} change${refused.size === 1 ? "" : "s"} not saved`;
        button.addEventListener("click", () => field(refused.keys().next().value)?.focus());
        status.replaceChildren(button);
      } else {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Try again";
        button.addEventListener("click", save);
        status.replaceChildren("Couldn’t save · ", button);
      }
    }

    form.addEventListener("input", (event) => {
      const el = event.target;
      if (!ignored(el) && el.tagName !== "SELECT" && TEXT.test(el.type || "")) typed.add(el.name);
    });
    form.addEventListener("change", (event) => {
      if (!ignored(event.target)) save();
    });
    form.addEventListener("keydown", (event) => {
      // Enter in a text field saves it, rather than pressing the form's first button.
      const el = event.target;
      if (event.key === "Enter" && el.tagName === "INPUT" && TEXT.test(el.type || "") && !ignored(el)) {
        event.preventDefault();
        save();
      }
    });
    form.addEventListener("submit", (event) => {
      const button = event.submitter;
      if (!button || !button.name || (button.name === "action" && button.value === "save")) {
        event.preventDefault();
        save();
      } else {
        leaving = true;
      }
    });
    window.addEventListener("pagehide", () => {
      if (typed.size) post().catch(() => {});
    });
    window.addEventListener("beforeunload", (event) => {
      if (!leaving && (refused.size || failed)) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  });
})();
