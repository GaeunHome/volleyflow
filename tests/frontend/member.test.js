const assert = require("node:assert/strict");
const test = require("node:test");
const { load } = require("./harness.js");

test("test_next_game_after_taipei_midnight_skips_both_cancellations", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date("2031-09-29T16:00:00Z") });
  const api = load("member.html");
  const games = [
    { date: "2031-09-29", status: "scheduled" },
    { date: "2031-09-30", status: "cancelled_unrefunded" },
    { date: "2031-10-01", status: "cancelled_refunded" },
    { date: "2031-10-02", status: "scheduled" },
  ];
  globalThis.fetch = async (url) => ({
    ok: true,
    json: async () => (url.endsWith("/clubs/1/seasons") ? [{ id: 2 }] : { games }),
  });

  await api.fillClubNextGame(1);

  assert.match(api.elements["pick-when-1"].textContent, /^10\/2/);
});
