// Runs in each of the app's pages after js/common/ and before the page's own
// script, replacing what only makes sense with LINE and a real server.

/** Replaces the one in js/common/api.js, as does the next. */
function apiBase() {
  return DEMO_API;
}

/** Signed in as whoever the surrounding page says, with no LINE. */
function devIdentityName() {
  return window.parent.demo.personName();
}

// Links out of the app lead to LINE, where this club does not exist.
document.addEventListener(
  "click",
  (event) => {
    const link = event.target.closest?.("a[href]");
    if (link && link.origin !== location.origin) {
      event.preventDefault();
      toast("試用版不連線至 LINE");
    }
  },
  true
);
