# Visual checks

`node --test` and pytest cannot see a page. Real bugs have shipped past
every static check this project has — `[hidden]` losing to a class's own
`display`, iOS time inputs overflowing, roster rows coming out different
heights, a tab handler swallowing every control in the sheet, and a
screen that flipped a change back for half a second before flipping it
forward again — and each was found only by looking.

These render the real `frontend/js/` and `frontend/css/` in a real browser and
assert on what can be measured, which is what separates "the markup looks
right" from "the page is right".

    npm install --no-save playwright

| Script | What it asks | When to run it |
|---|---|---|
| `check.js` | geometry: row heights, overflow, tap target sizes, input font sizes, the busy state | after changing layout |
| `smoke.js` | does every button do *anything* | after changing a click handler |
| `feedback.js` | does every button do it *immediately* — within 200ms, by drawing the change, going busy, or showing 儲存中 | after changing anything that writes |
| `chaos.js` | two people hammering one game, and a change that must not flip back | after changing who may be on a roster |
| `adverse.js` | the same on a 2.5-second network, plus a write the server refuses | after changing anything optimistic |
| `firstrun.js` | what somebody new meets on an empty database | after changing an empty state or the first club |
| `join.js` | opening an invite link, asking to join, being let in | after changing invites or approval |
| `nextseason.js` | 開新一季, from the settings page to 帳務 · 季費 | after changing the season wizard |
| `tabs.js` | two tabs on two clubs, neither dragging the other | after changing how the club or season is remembered |
| `gamedates.js` | moving one game to another date, with what was recorded against it | after changing the season's game list |
| `unsettle.js` | settling a season and undoing it, including cash already paid out | after changing settlement or the ledger |
| `memberweek.js` | 請假 → 指定代打 → 收回 → 取消請假 → 我的帳務, as a member | after changing the hero card or the game sheet |
| `waitlist.js` | a full game, a queued guest, an absence, the promotion, the money | after changing capacity, the queue or drop-in billing |
| `organizerday.js` | 待辦 → 核准 → 指定代打 → 收季費 → 復原收款 | after changing the overview, approvals or payments |
| `clubpicker.js` | which club a member is shown when the device remembers none, or one from the menu, and that 我的帳務 follows the chosen club | after changing club selection |
| `gameprice.js` | pricing one night at a different venue, through the game sheet | after changing per-game pricing |
| `demo.js` | the public demo starts, both people can use it, and it reaches nothing it should not | after changing `demo/` or its build |
| `loadtime.js` | how long each page takes to show real content, cold and warm | after changing what a page loads |

All of them need a Chromium; they use the Edge already installed on Windows.
Every one but `check.js` and `demo.js` also needs both local servers up
and seed data, and they press destructive controls — point them only at a
local server and re-run `scripts/seed_dev.py` afterwards.

Only `demo.js` is in CI (`demo.yml`), because its backend runs on library
versions nothing else tests. For the others a headless browser download on
every push costs more than it catches at this size.

## README screenshots

Start both local servers with development sign-in enabled, then run from
the repository root:

```sh
uv run python scripts/seed_dev.py
node tests/visual/readme_shots.js
```

This captures the seed organizer's member page, attendance sheet and
season fees at 390×844 with 2× scaling and the light theme. The capture
clock follows the seed schedule, which supplies the dates printed in the
images.

## Why `feedback.js` is separate from `smoke.js`

`smoke.js` waits 900ms and asks whether anything happened, which catches
a control wired to nothing. `feedback.js` asks whether the response is
immediate: within about 200ms a control owes either the change itself, a
spinner on the control, or the page's 儲存中 marker.
