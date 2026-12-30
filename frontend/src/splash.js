// The opening screen lives in index.html, so it paints with the page before
// any script runs. Once the app has its theme and first data, hideSplash()
// plays the way out (index.html has the styles) and removes the screen.

const MIN_SHOWN_MS = 700;  // from page start, so a fast start doesn't flash it
const MAX_WAIT_MS = 10000; // a slow backend still gets the app's own "Connecting…"
const OUT_MS = 900;        // the longest transition in index.html, plus a margin

let done = false;

export function hideSplash() {
  if (done) return;
  done = true;
  const root = document.documentElement;
  const splash = document.getElementById("splash");
  if (!splash) { root.classList.remove("splashing"); return; }
  setTimeout(() => requestAnimationFrame(() => {
    root.classList.add("splash-out");
    splash.classList.add("out");
    setTimeout(() => {
      splash.remove();
      root.classList.remove("splashing", "splash-out");
    }, OUT_MS);
  }), Math.max(0, MIN_SHOWN_MS - performance.now()));
}

setTimeout(hideSplash, MAX_WAIT_MS);
