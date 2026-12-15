"use strict";
// Lets the app run behind a path prefix (e.g. https://institute.example/journey/).
// The mount point is derived from this script's own URL, so no build-time setting
// is needed: /assets/base.js -> "" and /journey/assets/base.js -> "/journey".
// Root-relative API paths ("/candidate/...") are then resolved against it.
(() => {
  const base = new URL("..", document.currentScript.src).pathname.replace(
    /\/$/,
    "",
  );
  window.APP_BASE = base;
  if (!base) return;
  const original = window.fetch.bind(window);
  window.fetch = (input, init) =>
    original(
      typeof input === "string" && input.startsWith("/") && !input.startsWith("//")
        ? base + input
        : input,
      init,
    );
})();
