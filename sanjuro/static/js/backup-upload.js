// Adding a backup (Backup & restore, and restoring onto a new server): choosing or dropping the file uploads it.
(() => {
  const form = document.querySelector("[data-backup-upload]");
  if (!form) return;
  const zone = form.querySelector("[data-drop]");
  const input = form.querySelector("input[type=file]");
  const send = () => {
    const title = form.querySelector("[data-drop-title]");
    if (title) title.textContent = `Uploading ${input.files[0].name}…`;
    zone.classList.add("is-sending");
    form.submit();
  };
  input.addEventListener("change", () => input.files.length && send());
  ["dragenter", "dragover"].forEach((type) => zone.addEventListener(type, (event) => { event.preventDefault(); zone.classList.add("is-over"); }));
  zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("is-over");
    if (!event.dataTransfer.files.length) return;
    input.files = event.dataTransfer.files;
    send();
  });
  // Back from the next page: ready for another file.
  window.addEventListener("pageshow", (event) => event.persisted && location.reload());
})();
