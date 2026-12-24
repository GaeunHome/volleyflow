const assert = require("node:assert/strict");
const test = require("node:test");
const { load } = require("./harness.js");

test("test_taipei_date_skipped_by_the_device_keeps_its_day_and_weekday", (t) => {
  const deviceZone = process.env.TZ;
  process.env.TZ = "Pacific/Apia";
  t.after(() => {
    if (deviceZone === undefined) delete process.env.TZ;
    else process.env.TZ = deviceZone;
  });
  t.mock.timers.enable({ apis: ["Date"], now: new Date("2011-12-30T15:59:00Z") });
  const { describeDate } = load();

  const game = describeDate("2011-12-30");

  assert.deepEqual([game.isToday, game.day, game.weekday], [true, "30", "週五"]);
  assert.equal(game.label, "12/30（週五）");
});

test("a stored time reads the same in every browser, midnight and New Year included", () => {
  const { stampTime } = load();

  assert.equal(stampTime("2031-10-01T14:30:00"), "10/1 22:30");
  assert.equal(stampTime("2031-01-06T16:05:09.123456"), "1/7 00:05");
  assert.equal(stampTime("2030-12-31T23:59:59"), "1/1 07:59");
  assert.equal(stampTime("2031-10-01T22:30:00+08:00"), "10/1 22:30");
});
