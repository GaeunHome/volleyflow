// The signup sheet tells a member, before they press anything, who gets a
// place and who queues and what that costs; then it draws the result
// before the server answers. Both have to match what the server will do,
// or the screen promises a place or a price that never happens.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness.js");

const { adoptSignupIds, guessSignupPlacement, signupResultMessage, signupRowsHtml, signupTotal } =
  load("member.html");

function seasonWithRoom(free) {
  const members = [{ name: "周安" }, { name: "林書妤" }, { name: "翔" }];
  return {
    capacity: members.length + free,
    members,
    games: [{ id: 5, absences: [], confirmed_drop_ins: [], waitlist_entries: [] }],
  };
}

const person = (name, extra = {}) => ({
  player_name: name,
  gender: null,
  player_id: null,
  ...extra,
});

test("open places go in list order and whoever is left over queues", () => {
  const season = seasonWithRoom(1);

  const placed = guessSignupPlacement(season, 5, [person("阿凱"), person("小明")], "周安");

  assert.deepEqual(placed, { confirmedNames: ["阿凱"], queuedNames: ["小明"] });
  const game = season.games[0];
  assert.deepEqual(
    game.confirmed_drop_ins.map((d) => d.player_name),
    ["阿凱"]
  );
  assert.deepEqual(
    game.waitlist_entries.map((w) => w.player_name),
    ["小明"]
  );
});

test("a member's leave is a place the guess can give away", () => {
  const season = seasonWithRoom(0);
  season.games[0].absences.push({ player_name: "翔" });

  const placed = guessSignupPlacement(season, 5, [person("阿凱")], "周安");

  assert.deepEqual(placed.confirmedNames, ["阿凱"]);
});

test("signing yourself up names nobody as having brought you", () => {
  const season = seasonWithRoom(2);

  guessSignupPlacement(season, 5, [person("周安"), person("阿凱")], "周安");

  assert.deepEqual(
    season.games[0].confirmed_drop_ins.map((d) => d.brought_by_name),
    [null, "周安"]
  );
});

test("a game no longer in the season places nobody", () => {
  assert.equal(guessSignupPlacement(seasonWithRoom(2), 99, [person("阿凱")], "周安"), null);
});

test("the guessed rows take the ids the server gave them", () => {
  const season = seasonWithRoom(1);
  guessSignupPlacement(season, 5, [person("阿凱"), person("小明")], "周安");

  const held = adoptSignupIds(season, 5, {
    results: [
      { status: "confirmed", id: 40, player_id: 8 },
      { status: "waitlisted", id: 41, player_id: 9 },
    ],
  });

  assert.equal(held, true);
  const game = season.games[0];
  assert.equal(game.confirmed_drop_ins[0].id, 40);
  assert.equal(game.confirmed_drop_ins[0].player_id, 8);
  assert.equal(game.waitlist_entries[0].id, 41);
});

test("the server placing people differently means re-reading the season", () => {
  const season = seasonWithRoom(1);
  guessSignupPlacement(season, 5, [person("阿凱")], "周安");

  // Somebody else took the last place first.
  const held = adoptSignupIds(season, 5, { results: [{ status: "waitlisted", id: 41 }] });

  assert.equal(held, false);
  assert.equal(season.games[0].confirmed_drop_ins[0].id, -1);
});

test("moving somebody this screen cannot name means re-reading the season", () => {
  const season = seasonWithRoom(1);
  guessSignupPlacement(season, 5, [person("阿凱")], "周安");

  const held = adoptSignupIds(season, 5, {
    results: [{ status: "confirmed", id: 40, player_id: 8, displaced_player_id: 3 }],
  });

  assert.equal(held, false);
});

test("the toast says who is playing and who is queued", () => {
  const confirmed = { status: "confirmed" };
  const queued = { status: "waitlisted" };

  assert.equal(signupResultMessage([confirmed]), "報名成功，已加入出席名單");
  assert.equal(signupResultMessage([confirmed, confirmed]), "報名成功，2 位已加入出席名單");
  assert.equal(signupResultMessage([queued]), "已加入候補名單");
  assert.equal(signupResultMessage([queued, queued]), "2 位已加入候補名單");
  assert.equal(signupResultMessage([confirmed, queued, queued]), "報名完成：1 位出席，2 位候補");
});

test("nobody chosen yet shows no figure, since $0 would read as free", () => {
  assert.deepEqual(signupTotal(0, 0, 235), { amount: "—", breakdown: "先新增報名對象" });
});

test("only the people who get a place are charged", () => {
  assert.deepEqual(signupTotal(2, 0, 235), { amount: "$470", breakdown: "2 位 × $235" });
  assert.deepEqual(signupTotal(1, 2, 235), {
    amount: "$235",
    breakdown: "1 位 × $235；候補 2 位遞補上才收",
  });
});

test("everybody queued owes nothing yet", () => {
  assert.deepEqual(signupTotal(0, 2, 235), {
    amount: "—",
    breakdown: "候補 2 位・遞補上才收，每位 $235",
  });
});

test("rows past capacity are marked 候補 and only you cannot be removed", () => {
  const html = signupRowsHtml(
    [{ name: "周安", self: true }, { name: "阿凱" }, { name: "<b>小明</b>" }],
    16,
    18
  );
  const rows = html.split('<div class="su-row').slice(1);

  assert.equal(rows.length, 3);
  assert.doesNotMatch(rows[0], /候補|data-drop/);
  assert.match(rows[0], /周安（你）/);
  assert.doesNotMatch(rows[1], /候補/);
  assert.match(rows[1], /data-drop="1"/);
  assert.match(rows[2], /^ wait"/);
  assert.match(rows[2], /&lt;b&gt;小明&lt;\/b&gt;/);
});

test("an empty list says so", () => {
  assert.match(signupRowsHtml([], 10, 18), /尚未加入任何人/);
});
