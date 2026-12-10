// The calendar stays on the month you moved to, rather than jumping back
// to the next game's month on every repaint, including the one a tap
// causes.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load, makeElement } = require("./harness.js");

const games = [
  { id: 1, date: "2031-09-02" },
  { id: 2, date: "2031-10-07" },
];

function goToNextMonth(el) {
  el.onclick({
    target: { closest: (sel) => (sel === ".mcal-nav" ? { dataset: { dir: "1" } } : null) },
  });
}

test("picking a date in the next month keeps that month on screen", () => {
  const { renderMonthCalendar } = load();
  const el = makeElement();
  renderMonthCalendar(el, games, () => {}, { viewKey: 7 });
  goToNextMonth(el);

  renderMonthCalendar(el, games, () => {}, { viewKey: 7, selectedId: 2 });

  assert.match(el.innerHTML, /2031 年 10 月/);
});

test("a background repaint doesn't move the month either", () => {
  const { renderMonthCalendar } = load();
  const el = makeElement();
  renderMonthCalendar(el, games, () => {}, { viewKey: 7, selectedId: 1 });
  goToNextMonth(el);

  renderMonthCalendar(el, games, () => {}, { viewKey: 7, selectedId: 1 });

  assert.match(el.innerHTML, /2031 年 10 月/);
});

test("another season starts from its own next game", () => {
  const { renderMonthCalendar } = load();
  const el = makeElement();
  renderMonthCalendar(el, games, () => {}, { viewKey: 7 });
  goToNextMonth(el);

  renderMonthCalendar(el, games, () => {}, { viewKey: 8 });

  assert.match(el.innerHTML, /2031 年 9 月/);
});

test("test_taipei_game_on_a_device_skipped_date_stays_selectable", (t) => {
  const original = process.env.TZ;
  process.env.TZ = "Pacific/Apia";
  t.after(() => {
    if (original === undefined) delete process.env.TZ;
    else process.env.TZ = original;
  });
  t.mock.timers.enable({ apis: ["Date"], now: new Date("2011-12-30T15:59:00Z") });
  const { renderMonthCalendar } = load();
  const calendar = makeElement();
  const picked = [];

  renderMonthCalendar(calendar, [{ id: 17, date: "2011-12-30" }], (id) => picked.push(id));
  calendar.onclick({
    target: {
      closest: (selector) =>
        selector === ".mcal-cell.has-game" ? { dataset: { gameId: "17" } } : null,
    },
  });

  assert.match(calendar.innerHTML, /class="mcal-cell today has-game" data-game-id="17"/);
  assert.deepEqual(picked, [17]);
});
