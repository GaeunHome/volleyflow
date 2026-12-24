// What a page says when a read fails or arrives late. The first request of
// the day may meet a sleeping server, so a failure has to read as one, not
// as "you are in no club", and never leave 載入中 up for good.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness.js");

const ok = (body) => ({ ok: true, status: 200, json: async () => body });
const badGateway = () => ({ ok: false, status: 502, json: async () => ({}) });

/** Lets everything already under way finish. */
async function quiet() {
  for (let i = 0; i < 60; i++) await new Promise((resolve) => setImmediate(resolve));
}

/** Opens a page signed in as Veylo, answering each request from `answers`,
 * a list of [url pattern, response]; anything else is a 502. */
async function open(page, answers) {
  const settled = [];
  const api = load(page, {
    search: "?as=Veylo",
    before({ elements, makeElement, makeSelect }) {
      globalThis.location.hostname = "localhost";
      for (const id of ["club-picker", "season-picker"]) {
        elements[id] = Object.assign(makeSelect(), { addEventListener() {} });
      }
      // The organizer page wires the button inside this sheet as it loads.
      globalThis.document.getElementById("game-sheet-backdrop").querySelector = makeElement;
      // Retries wait between attempts; the test need not.
      globalThis.setTimeout = (fn) => {
        setImmediate(fn);
        return 0;
      };
      globalThis.fetch = async (url) => {
        settled.push(String(url));
        const answer = answers.find(([pattern]) => pattern.test(String(url)));
        return answer ? answer[1] : badGateway();
      };
    },
  });
  await quiet();
  return { api, hero: api.elements["hero-wrap"].innerHTML, asked: settled };
}

const ME = [/\/players\/identify$/, ok({ id: 7, name: "Veylo" })];
const CLUBS = [{ id: 1, name: "晴光館", role: "organizer", status: "active" }];

const realTimeout = globalThis.setTimeout;
test.afterEach(() => {
  globalThis.setTimeout = realTimeout;
});

for (const page of ["member.html", "organizer.html"]) {
  test(`${page}: a server that never answers sign-in is not blamed on LINE`, async () => {
    const { hero } = await open(page, []);

    assert.match(hero, /連不上伺服器/);
    assert.doesNotMatch(hero, /請用 LINE 開啟|尚未選擇身分/);
  });

  test(`${page}: a season that cannot be read offers to reload`, async () => {
    const { hero, asked } = await open(page, [
      ME,
      [/\/players\/7\/clubs$/, ok(CLUBS)],
      [/\/clubs$/, ok(CLUBS)],
      [/\/clubs\/1\/seasons$/, ok([{ id: 5, first_game_date: "2031-01-07" }])],
    ]);

    assert.ok(asked.some((url) => /\/seasons\/5$/.test(url)));
    assert.match(hero, /連不上伺服器/);
    assert.match(hero, /重新載入/);
    assert.doesNotMatch(hero, /spinner/);
  });
}

test("a club list that cannot be read does not say the member is in no club", async () => {
  const { hero } = await open("member.html", [ME]);

  assert.match(hero, /連不上伺服器/);
  assert.doesNotMatch(hero, /尚未加入/);
});

test("somebody who really is in no club is told so", async () => {
  const { hero } = await open("member.html", [ME, [/\/players\/7\/clubs$/, ok([])]]);

  assert.match(hero, /尚未加入任何球隊/);
});

test("a payment just recorded is not undone by balances asked for before it", async () => {
  const api = load("organizer-ledger.html");
  const owes = { player_id: 1, balance: "-100", season_total: "-100", through_season: "-100" };
  const season = {
    id: 5,
    settled_at: null,
    previous_season_settled: true,
    games: [{ id: 9, date: "2031-01-07", status: "scheduled", absences: [], share: "100" }],
    members: [{ id: 1, name: "Alice", linked: true, fee_notice_sent_at: null }],
  };
  const waiting = [];
  let holdBalances = false;
  globalThis.fetch = async (url, options) => {
    if (options?.method === "POST") return new Promise(() => {});
    if (/\/balances/.test(url)) {
      if (!holdBalances) return ok([owes]);
      return new Promise((resolve) => waiting.push(() => resolve(ok([owes]))));
    }
    return /\/settlement$/.test(url) ? badGateway() : ok(season);
  };
  api.loadLedger(5);
  await quiet();
  holdBalances = true;
  api.loadLedger(5);
  await quiet();

  api.submitPayment(1, 100);
  assert.equal(waiting.length, 1);
  assert.equal(api.balanceOf(1).through_season, "0");
  waiting.shift()();
  await quiet();

  assert.equal(api.balanceOf(1).through_season, "0");
});

test("the ledger page shows stored times as read in Taipei", () => {
  const api = load("organizer-ledger.html");
  const member = {
    id: 1,
    name: "Alice",
    linked: true,
    fee_notice_sent_at: "2031-01-06T17:30:00",
  };
  api.applyBalances([
    { player_id: 1, balance: "0", season_total: "0", through_season: "0", season_fee_charged: "0" },
  ]);
  const season = {
    id: 5,
    previous_season_settled: true,
    games: [{ id: 9, date: "2031-01-07", status: "scheduled", absences: [] }],
    members: [member],
  };

  assert.match(api.feeNoticeState(season, "2031-01-07").text, /1\/7 01:30/);
});
