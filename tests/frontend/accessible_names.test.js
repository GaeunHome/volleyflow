const assert = require("node:assert/strict");
const test = require("node:test");
const { sourceOf } = require("./harness.js");

test("visible form controls have an explicit Traditional Chinese name", () => {
  const pages = [
    "member.html",
    "organizer.html",
    "organizer-settings.html",
    "organizer-members.html",
    "organizer-ledger.html",
    "js/common/game-sheet.js",
    "js/pages/organizer-ledger.js",
  ];
  const unnamed = [];

  for (const page of pages) {
    const source = sourceOf(page).replace(/<!--[\s\S]*?-->|\/\*[\s\S]*?\*\//g, "");
    const labels = new Map(
      [...source.matchAll(/<label for="([^"]+)">([^<]+)<\/label>/g)].map(([, id, name]) => [
        id,
        name,
      ])
    );
    for (const [control] of source.matchAll(/<(?:input|select|textarea)\s[^>]*>/g)) {
      if (/\b(?:aria-hidden="true"|type="hidden")/.test(control)) continue;
      const id = /\bid="([^"]+)"/.exec(control)?.[1];
      const name = /\baria-label="([^"]+)"/.exec(control)?.[1] || labels.get(id);
      if (!/\p{Script=Han}/u.test(name || "")) unnamed.push(`${page} ${id || control}`);
    }
  }

  assert.deepEqual(unnamed, []);
});
