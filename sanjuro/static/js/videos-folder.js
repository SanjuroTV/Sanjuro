// Library → Videos folder: the read-only switch mounts the drive another way at once. That takes a moment, so the page is loaded again to say how it went.
document.querySelectorAll("form[data-submit-on-change]").forEach((form) => {
  const box = form.querySelector('input[type="checkbox"]');
  box.addEventListener("change", () => {
    form.requestSubmit();
    form.setAttribute("aria-busy", "true");
    box.disabled = true;
  });
  // Back from another page: as it was when the page was made.
  addEventListener("pageshow", (event) => event.persisted && location.reload());
});
