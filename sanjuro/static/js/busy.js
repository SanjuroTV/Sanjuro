// The bar that moves without saying how far the work is (`busy_bar`, templates/_macros.html). A page that follows some work is loaded again
// every few seconds, or has the part with the bar replaced, and the bar would start over each time. So where it is goes by the
// clock, not by when it was drawn.
(() => {
  if (window.sanjuroBusy) return; // there already, for another bar
  window.sanjuroBusy = true;
  const keepTime = () => {
    document.querySelectorAll(".is-busy > i").forEach((bar) => {
      bar.getAnimations().forEach((moving) => {
        moving.startTime = -(performance.timeOrigin % moving.effect.getTiming().duration);
      });
    });
  };
  keepTime();
  // Firefox only starts it once the page is first drawn.
  document.addEventListener("animationstart", keepTime);
  // Called before what's new is drawn.
  new MutationObserver(keepTime).observe(document.body, { childList: true, subtree: true });
})();
