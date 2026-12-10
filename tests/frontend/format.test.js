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
