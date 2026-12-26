// About's license pages: a row's license is fetched the first time it's opened (`data-license`, its address), so the
// page doesn't carry them all. Until it comes, or if it can't, the row has a link to it.
document.querySelectorAll("details.ab-item").forEach((row) => {
  const place = row.querySelector("[data-license]");
  if (!place) return;
  let asked = false;
  row.addEventListener("toggle", async () => {
    if (!row.open || asked) return;
    asked = true;
    try {
      const response = await fetch(place.dataset.license, { headers: { Accept: "text/html", "X-Fragment": "1" } });
      if (!response.ok || response.redirected) throw new Error(response.status);
      place.innerHTML = await response.text();
    } catch (error) {
      asked = false; // opening it again tries again
    }
  });
});
