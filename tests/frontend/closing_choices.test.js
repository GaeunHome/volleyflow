// Deciding each member's money while settling, rather than afterwards.
//
// The subtle part is which figure a row shows. The settlement has not
// been written yet, so a member's balance does not include the refund it
// is about to credit them — someone owed exactly their refund would read
// as 已結清 and never be offered the payout. renderClosingChoices adds
// the pending refund in; these pin that.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness.js");

test("settling without a preview exits before confirmation or a write", async () => {
  const { settleSeason } = load("organizer-ledger.html");
  const confirm = globalThis.confirm;
  const fetch = globalThis.fetch;
  globalThis.confirm = () => assert.fail("Settlement requests confirmation without a preview.");
  globalThis.fetch = () => assert.fail("Settlement writes without a preview.");
  try {
    await settleSeason();
  } finally {
    globalThis.confirm = confirm;
    globalThis.fetch = fetch;
  }
});

for (const [scenario, updated] of [
  ["amount", "-110"],
  ["direction", "235"],
]) {
  test(`test_refreshed_cash_${scenario}_clears_only_the_changed_selection`, async () => {
    const api = load("organizer-ledger.html");
    const members = [
      { id: 2, name: "Bob" },
      { id: 3, name: "Alice" },
    ];
    const season = { id: 5, settled_at: null, members, games: [] };
    const preview = { members: members.map(({ id }) => ({ player_id: id, refund: "0" })) };
    let amount = "-235";
    const requests = [];
    globalThis.fetch = async (url, options) => {
      if (url.endsWith("/settle")) {
        requests.push(JSON.parse(options.body));
        return { ok: false, status: 409, json: async () => ({}) };
      }
      let body = [];
      if (url.endsWith("/seasons/5")) body = season;
      if (url.endsWith("/settlement")) body = preview;
      if (url.includes("/balances?")) {
        body = members.map(({ id }) => ({
          player_id: id,
          through_season: id === 2 ? amount : "-100",
        }));
      }
      return { ok: true, json: async () => body };
    };

    await api.loadLedger(5);
    await new Promise(setImmediate);
    api.pickClosing(2, "cash");
    api.pickClosing(3, "cash");
    assert.equal(api.elements["closing-cash"].textContent, "+$335");

    amount = updated;
    await api.loadLedger(5);
    await new Promise(setImmediate);
    await api.settleSeason();

    assert.match(
      api.elements["closing-preview"].innerHTML,
      /aria-checked="true"\s+class="selected"\s+onclick="pickClosing\(2, 'keep'\)"/
    );
    assert.equal(api.elements["closing-cash"].textContent, "+$100");
    assert.deepEqual(requests, [{ cash: [{ player_id: 3, amount: "100" }] }]);
  });
}

test("the ledger opens its selected tab while settlement waits for its preview", async () => {
  for (const [hash, selected] of [
    ["", "dropin"],
    ["#fee", "fee"],
    ["#settle", "closing"],
  ]) {
    const api = load("organizer-ledger.html");
    globalThis.location.hash = hash;
    const panels = ["fee", "dropin", "closing"].map((name) => ({ id: `tab-${name}` }));
    globalThis.document.querySelectorAll = (selector) => (selector === ".tab" ? panels : []);
    const season = { id: 5, settled_at: null, members: [], games: [] };
    let releasePreview;
    const preview = new Promise((resolve) => {
      releasePreview = resolve;
    });
    const fetch = globalThis.fetch;
    globalThis.fetch = async (url) => {
      if (url.endsWith("/settlement")) return preview;
      return { ok: true, json: async () => (url.endsWith(`/seasons/${season.id}`) ? season : []) };
    };

    try {
      await api.loadLedger(season.id);
      await new Promise(setImmediate);
      assert.equal(api.elements["ledger-tabs"].hidden, false);
      assert.deepEqual(
        panels.filter((panel) => !panel.hidden).map((panel) => panel.id),
        [`tab-${selected}`]
      );
      assert.equal(api.elements["settle-btn"].disabled, true);

      releasePreview({ ok: true, json: async () => ({ members: [] }) });
      await new Promise(setImmediate);
      assert.equal(api.elements["settle-btn"].disabled, false);
    } finally {
      releasePreview({ ok: false });
      globalThis.fetch = fetch;
    }
  }
});

/** A club where Alice paid up front and is owed a refund, Bob still owes
 * his fee, and Carol is square. */
function setup() {
  const api = load("organizer-ledger.html");
  api.applyBalances([
    { player_id: 1, balance: "0", season_total: "0", season_fee_charged: "235" },
    { player_id: 2, balance: "-235", season_total: "-235", season_fee_charged: "235" },
    { player_id: 3, balance: "0", season_total: "0", season_fee_charged: "235" },
  ]);
  const season = {
    id: 5,
    settled_at: null,
    members: [
      { id: 1, name: "Alice", gender: "female" },
      { id: 2, name: "Bob", gender: "male" },
      { id: 3, name: "Carol", gender: "female" },
    ],
  };
  const preview = {
    members: [
      { player_id: 1, player_name: "Alice", refund: "235", net: "235" },
      { player_id: 2, player_name: "Bob", refund: "0", net: "-235" },
      { player_id: 3, player_name: "Carol", refund: "0", net: "0" },
    ],
  };
  api.renderClosingChoices(season, preview);
  return { api, list: api.elements["closing-preview"], cash: api.elements["closing-cash"] };
}

test("a member owed only the refund about to be credited is still offered it", () => {
  // Alice's balance is 0 right now; the refund is what makes her owed.
  const { list } = setup();

  assert.match(list.innerHTML, /Alice/);
  assert.match(list.innerHTML, /應退 \$235/);
});

test("somebody who owes is offered 已收, somebody owed is offered 退款", () => {
  const { list } = setup();

  assert.match(list.innerHTML, /應收 \$235/, "Bob owes his fee");
  assert.match(list.innerHTML, /退款/);
  assert.match(list.innerHTML, /已收/);
});

test("a settled-up member is left out entirely", () => {
  const { list } = setup();

  assert.doesNotMatch(list.innerHTML, /Carol/, "nothing to decide for a zero balance");
});

test("every row starts on 保留至下一季", () => {
  const { list } = setup();

  const kept = list.innerHTML.match(
    /aria-checked="true"\s+class="selected"\s+onclick="pickClosing\(\d, 'keep'\)"/g
  );
  assert.equal((kept || []).length, 2);
});

test("a choice here looks like a choice, not like 已收 on the 季費 tab", () => {
  // 已收 on 季費 records the moment it is pressed; these record only when
  // 結算此季 is. The same solid green would read as money already booked.
  const { list } = setup();

  assert.doesNotMatch(list.innerHTML, /class="paid"/);
  assert.match(list.innerHTML, /class="seg-pick"/);
});

test("the line under the list says what settling will write", () => {
  const { api } = setup();
  const pending = api.elements["closing-pending"];

  assert.equal(pending.textContent, "結算時記錄：現金收付 0 筆，保留 2 筆。");
  api.pickClosing(2, "cash");
  assert.equal(pending.textContent, "結算時記錄：現金收付 1 筆，保留 1 筆。");
});

function seasonEnding(lastDate, games = []) {
  return {
    games: [...games, { id: 99, date: lastDate, status: "scheduled", absences: [] }],
  };
}

test("settling opens three weeks before the last game", () => {
  const { settleBlocker } = load("organizer-ledger.html");
  const season = seasonEnding("2026-12-23");

  assert.equal(settleBlocker(season, "2026-12-01"), "12/2 起可結算（最後一場前 3 週）。");
  assert.equal(settleBlocker(season, "2026-12-02"), null);
});

test("test_taipei_settlement_window_opens_on_the_device_skipped_date", (t) => {
  const deviceZone = process.env.TZ;
  process.env.TZ = "Pacific/Apia";
  t.after(() => {
    if (deviceZone === undefined) delete process.env.TZ;
    else process.env.TZ = deviceZone;
  });
  const { settleBlocker } = load("organizer-ledger.html");
  const season = seasonEnding("2012-01-20");

  assert.match(settleBlocker(season, "2011-12-29"), /^12\/30 起可結算/);
  assert.equal(settleBlocker(season, "2011-12-30"), null);
});

test("an open slot still to come holds it back; one already played does not", () => {
  const { settleBlocker } = load("organizer-ledger.html");
  const gap = [{ id: 1, player_name: "Alice", filled_by: null }];
  const filled = [{ id: 2, player_name: "Bob", filled_by: "Carol" }];

  const ahead = seasonEnding("2026-12-23", [
    { id: 1, date: "2026-12-09", status: "scheduled", absences: gap },
  ]);
  const played = seasonEnding("2026-12-23", [
    { id: 1, date: "2026-11-25", status: "scheduled", absences: gap },
    { id: 2, date: "2026-12-09", status: "scheduled", absences: filled },
  ]);

  assert.equal(settleBlocker(ahead, "2026-12-05"), "12/9 尚有缺額，補齊後可結算。");
  assert.equal(settleBlocker(played, "2026-12-05"), null);
});

test("the cash figure is money in less money out", () => {
  const { api, cash } = setup();

  assert.equal(cash.textContent, "—", "nothing decided yet");

  api.pickClosing(2, "cash"); // Bob hands over $235
  assert.equal(cash.textContent, "+$235");

  api.pickClosing(1, "cash"); // Alice is handed $235 back
  assert.equal(cash.textContent, "—".replace("—", "$0"));

  api.pickClosing(2, "keep");
  assert.equal(cash.textContent, "−$235", "only the payout is left");
});
