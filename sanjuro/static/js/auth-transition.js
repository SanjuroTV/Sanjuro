// The sign-in pages' transition between Sign in and Create account (auth.css, `@view-transition`). Loaded in the
// head, before the page is shown, and listening for the transition as the page is revealed: without this, moving
// to Create account sometimes skipped its transition (seen in testing; with it in place, it never did). It also
// skips the transition for anyone who asks for less motion, as auth.css does.
addEventListener("pagereveal", (event) => {
  if (event.viewTransition && matchMedia("(prefers-reduced-motion: reduce)").matches) {
    event.viewTransition.skipTransition();
  }
});
