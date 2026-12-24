// What the app does when the browser refuses it storage: a phone set to
// block site data, or a private tab with no quota. Remembering a choice is
// a convenience, so losing it must never cost the page itself.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness.js");

const settle = () => new Promise((resolve) => setImmediate(resolve));

const CLUBS = [
  { id: 1, name: "晴光館", role: "member" },
  { id: 2, name: "河堤館", role: "member" },
];
const SEASONS = [
  { id: 11, first_game_date: "2031-01-07", last_game_date: "2031-03-25" },
  { id: 12, first_game_date: "2031-04-01", last_game_date: "2031-06-24" },
];

test("the profile page still signs in and says so when it cannot", async () => {
  const rejections = [];
  const note = (reason) => rejections.push(reason);
  process.on("unhandledRejection", note);

  const page = load("profile.html", { blockStorage: true });
  await settle();
  await settle();
  process.off("unhandledRejection", note);

  assert.deepEqual(rejections, []);
  assert.equal(page.elements["no-liff"].hidden, false);
  assert.match(page.elements["no-liff"].innerHTML, /LINE/);
});

test("the club and season pickers fill in when nothing can be remembered", async () => {
  const page = load("member.html", { blockStorage: true });
  const clubEl = page.makeSelect();
  const seasonEl = page.makeSelect();
  const shown = [];
  const errors = [];
  globalThis.fetch = async () => ({ ok: true, json: async () => SEASONS });

  await page.initClubAndSeasonPickers(
    "http://x",
    clubEl,
    seasonEl,
    "vf_season",
    (id) => shown.push(id),
    (e) => errors.push(e),
    null,
    { list: CLUBS, fresh: true }
  );
  seasonEl.value = "12";
  seasonEl.onchange();

  assert.deepEqual(errors, []);
  assert.equal(clubEl.value, "1");
  assert.equal(shown.at(-1), "12");
});

test("a choice still holds on this page when storage is blocked", () => {
  const page = load("member.html", { blockStorage: true });

  page.rememberId("vf_club", "2");
  assert.equal(page.currentClubId(), "2");

  page.forgetId("vf_club");
  assert.equal(page.currentClubId(), null);
});

test("a choice still holds when storage reads but has no room to write", () => {
  const page = load();
  const full = () => {
    throw new Error("QuotaExceededError");
  };
  sessionStorage.setItem = full;
  localStorage.setItem = full;

  page.rememberId("vf_club", "2");

  assert.equal(page.currentClubId(), "2");
});
