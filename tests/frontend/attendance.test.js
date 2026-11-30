// The game sheet's job is to answer "who is actually playing", which is
// members-minus-absences-plus-drop-ins. Getting that wrong on the day
// means turning up short, so the headline count and the list under it
// have to agree with each other and with the hero card.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load, makeElement } = require("./harness.js");

const {
  applyAutomaticPromotionLocally,
  applySubstituteLocally,
  completeGameDetailChange,
  markGameDetailChange,
  promoteWaitlistLocally,
  renderGameDetail,
} = load();

function fixture() {
  return {
    season: {
      id: 1,
      capacity: 18,
      share_per_game: "235",
      game_start_time: "18:30:00",
      game_end_time: "22:00:00",
      location: "晴光館",
      change_deadline_hours: 24,
      members: [
        { id: 1, name: "周安", gender: "male", linked: true },
        { id: 2, name: "林書妤", gender: "female", linked: true },
        { id: 3, name: "翔", gender: "male", linked: true },
        { id: 4, name: "阿Joy", gender: "female", linked: false },
      ],
    },
    game: {
      id: 10,
      date: "2026-09-15",
      status: "scheduled",
      locked: false,
      absences: [
        { id: 100, player_name: "林書妤", covered_by: "Jason" },
        { id: 101, player_name: "翔", covered_by: null },
      ],
      confirmed_drop_ins: [
        {
          id: 200,
          player_id: 9,
          player_name: "Jason",
          gender: "male",
          covering: "林書妤",
          linked: true,
        },
        {
          id: 201,
          player_id: 8,
          player_name: "Momo",
          gender: "male",
          covering: null,
          linked: false,
        },
      ],
      waitlist_entries: [{ id: 300, player_name: "芷若", gender: "female" }],
    },
  };
}

function render(options = {}) {
  const { season, game } = fixture();
  const el = makeElement();
  renderGameDetail(el, season, game, { viewerName: "周安", ...options });
  return el.innerHTML;
}

test("counts the people who will actually be there", () => {
  // 4 members - 2 absent + 2 drop-ins = 4
  const html = render();
  assert.match(html, /data-gd-tab="attending"[^>]*>出席 <b>4<\/b>/);
});

test("the hero's headcount matches the list beneath it", () => {
  // These are computed separately; if they ever disagree the screen is
  // lying to whoever is deciding whether to find another player.
  const html = render();
  assert.match(html, /class="count-big">4</);
});

test("a substitute is listed as playing, in the absent member's place", () => {
  const html = render();
  assert.match(html, /Jason/);
  assert.match(html, /代 林書妤/);
});

test("an uncovered absence is called out as a gap", () => {
  const html = render();
  assert.match(html, /缺額/);
  assert.match(html, /data-gd-tab="absent"[^>]*>請假 <b>2<\/b>/);
});

test("the game sheet tags nobody for having no account", () => {
  // A guest somebody brought already says who brought them, and a fixed
  // member the organizer typed in is not a guest, so no row needs 「訪客」.
  const html = render();
  assert.doesNotMatch(html, /訪客|guest-tag/);
});

test("the waitlist keeps its order and marks the viewer", () => {
  const { season, game } = fixture();
  game.waitlist_entries = [
    { id: 300, player_name: "芷若", gender: "female" },
    { id: 301, player_name: "周安", gender: "male" },
  ];
  const el = makeElement();
  renderGameDetail(el, season, game, { viewerName: "周安" });
  assert.match(el.innerHTML, /data-gd-tab="queued"[^>]*>候補 <b>2<\/b>/);
  assert.match(el.innerHTML, /（你）/);
});

test("a queued guest names who signed them up; a self-signup carries no note", () => {
  const { season, game } = fixture();
  game.waitlist_entries = [
    { id: 300, player_name: "芷若", gender: "female", brought_by_name: "周安" },
    { id: 301, player_name: "宋青", gender: "male", brought_by_name: null },
  ];
  const el = makeElement();
  renderGameDetail(el, season, game, {});
  assert.match(el.innerHTML, /芷若[\s\S]*?att-note by">周安 報名</);
  const self = el.innerHTML.split("宋青")[1].split("</div>")[0];
  assert.doesNotMatch(self, /att-note/, "the 候補 tab already says it");
});

test("editing controls appear only for a caller that can edit", () => {
  const readOnly = render();
  assert.doesNotMatch(readOnly, /data-mark-absent/);
  assert.doesNotMatch(readOnly, /data-open-add-dropin/);

  const editable = render({
    onRecordAbsence() {},
    onCancelAbsence() {},
    onRemoveDropIn() {},
    onAddDropIn() {},
  });
  assert.match(editable, /data-mark-absent/);
  assert.match(editable, /data-open-add-dropin/);
  assert.match(editable, /data-remove-drop-in/);
});

test("names are escaped — they come from LINE profiles", () => {
  const { season, game } = fixture();
  season.members.push({
    id: 5,
    name: "<img src=x onerror=alert(1)>",
    gender: null,
    linked: true,
  });
  const el = makeElement();
  renderGameDetail(el, season, game, {});
  assert.doesNotMatch(el.innerHTML, /<img src=x/);
});

test("a game with nobody in it says so rather than showing an empty box", () => {
  const { season, game } = fixture();
  season.members = [];
  game.absences = [];
  game.confirmed_drop_ins = [];
  const el = makeElement();
  renderGameDetail(el, season, game, {});
  assert.match(el.innerHTML, /尚無出席名單/);
});

test("controls come before the lists, never after them", () => {
  // The bug this locks out: every control rendered after the attendance,
  // absence and waitlist lists. On a full roster that's most of a screen
  // of names before you reach the button you opened the sheet to press,
  // so nobody found them. Scrolling must only ever reveal more names.
  const { season, game } = fixture();
  const el = makeElement();
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    extraHtml: '<button id="my-action">請假</button>',
    onAddDropIn() {},
    onRecordAbsence() {},
    onCancelAbsence() {},
    onRemoveDropIn() {},
  });

  const html = el.innerHTML;
  const action = html.indexOf("my-action");
  const addDropIn = html.indexOf("data-open-add-dropin");
  const lists = html.indexOf('class="gd-tabs"');

  assert.ok(action >= 0 && addDropIn >= 0 && lists >= 0, "all three rendered");
  assert.ok(action < lists, "my own action is above the names");
  assert.ok(addDropIn < lists, "the organizer's 新增臨打 is above them too");
});

test("the queue is a roster too, and removable through its own route", () => {
  // Two bugs at once. The rows were borderless text beside eighteen
  // bordered cards, so a queue of three read as nothing and got
  // reported as missing. And the remove control routed through the
  // drop-in handler, whose ids are a separate sequence — pressing it
  // could cancel a different person's confirmed signup.
  const { season, game } = fixture();
  const el = makeElement();
  const removed = { dropIn: [], waitlist: [] };
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onRemoveDropIn: (id) => removed.dropIn.push(id),
    onLeaveWaitlist: (id) => removed.waitlist.push(id),
  });

  assert.match(el.innerHTML, /att-row queued/, "same row shape as the attendance list");
  assert.doesNotMatch(el.innerHTML, /wl-row/);
  assert.match(el.innerHTML, /data-remove-waitlist="300"/);
  assert.doesNotMatch(
    el.innerHTML,
    /data-remove-drop-in="300"/,
    "a queue id must never reach the drop-in handler"
  );
});

test("without a waitlist handler the queue shows no remove button", () => {
  const { season, game } = fixture();
  const el = makeElement();
  renderGameDetail(el, season, game, { viewerName: "周安", onRemoveDropIn() {} });
  assert.doesNotMatch(el.innerHTML, /data-remove-waitlist/);
});

// The three groups are tabs, so the counts are always on screen and no
// group is buried under the eighteen names of another.
test("the tab strip carries all three counts at once", () => {
  const { season, game } = fixture();
  const el = makeElement();

  renderGameDetail(el, season, game, { viewerName: "周安" });

  // Two members still playing, two drop-ins standing in, two away, one
  // queued — the sum the sheet exists to do for you.
  assert.match(el.innerHTML, /data-gd-tab="attending"[^>]*>出席 <b>4<\/b>/);
  assert.match(el.innerHTML, /data-gd-tab="absent"[^>]*>請假 <b>2<\/b>/);
  assert.match(el.innerHTML, /data-gd-tab="queued"[^>]*>候補 <b>1<\/b>/);
});

test("a game with no price yet says nothing rather than $undefined", () => {
  // Seen in a rendered sheet: the fixture had no share and the hero
  // printed "每人 $undefined" straight at the reader.
  const { season, game } = fixture();
  const el = makeElement();
  delete game.share;

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.doesNotMatch(el.innerHTML, /undefined/);
  assert.doesNotMatch(el.innerHTML, /每人 <strong>\$<\/strong>/);
});

test("a group with nobody in it still gets a tab, showing zero", () => {
  // "我根本沒看到遞補的按鈕" — the queue section only existed once
  // somebody was in it, so the whole feature was invisible.
  const { season } = fixture();
  const el = makeElement();
  const quiet = {
    id: 1,
    date: "2026-10-06",
    status: "scheduled",
    locked: false,
    absences: [],
    confirmed_drop_ins: [],
    waitlist_entries: [],
  };

  renderGameDetail(el, season, quiet, { viewerName: "周安" });

  assert.match(el.innerHTML, /data-gd-tab="queued"[^>]*>候補 <b>0<\/b>/);
  assert.match(el.innerHTML, /無人候補/);
  assert.match(el.innerHTML, /無人請假/);
});

test("only the chosen group is shown", () => {
  const { season, game } = fixture();
  const el = makeElement();

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.match(el.innerHTML, /data-gd-panel="attending"(?![^>]*hidden)/);
  assert.match(el.innerHTML, /data-gd-panel="absent"[^>]*hidden/);
  assert.match(el.innerHTML, /data-gd-panel="queued"[^>]*hidden/);
});

test("新增臨打 opens the shared picker rather than signing anyone up directly", () => {
  // onAddDropIn only ever fires once the picker resolves with somebody
  // actually chosen — never straight off the trigger tap. The picker
  // itself builds its markup as an HTML string, so exercising the full
  // pick-and-confirm flow needs a real DOM; tests/visual/smoke.js presses
  // this for real and tests/visual/feedback.js times its response.
  const { season, game } = fixture();
  const el = makeElement();
  const added = [];
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onAddDropIn: (name) => added.push(name),
  });

  el.onclick({
    target: { closest: (s) => (s === "[data-open-add-dropin]" ? {} : null) },
  });

  assert.deepEqual(added, [], "nobody is added before a name is actually chosen");
});

test("a tap on a roster button is not swallowed by the tab strip", () => {
  // The bug, mine, found by clicking in a real browser: the container
  // remembers the open tab in a data attribute, and the tab handler
  // looked for a bare [data-gd-tab]. closest() therefore walked up from
  // any button in the sheet, hit the container, and every 請假 / 移除 /
  // 遞補 / 指定代打 tap was treated as a tab switch and did nothing.
  const { season, game } = fixture();
  const el = makeElement();
  const absences = [];
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onRecordAbsence: (name) => absences.push(name),
  });

  // The stored key must not be readable as one of the tab buttons.
  assert.equal(el.dataset.gdTab, undefined, "the container's own key is named apart");
  assert.equal(el.dataset.gdActiveTab, "attending");
  // And the markup a tab handler looks for is a button, not the container.
  assert.match(el.innerHTML, /<button[^>]*data-gd-tab="attending"/);
});

test("the chosen group survives a repaint", () => {
  // Every action repaints this sheet. Losing the tab each time is one
  // of the "it jumps around" complaints.
  const { season, game } = fixture();
  const el = makeElement();
  el.dataset.gdActiveTab = "queued";

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.equal(el.dataset.gdActiveTab, "queued");
  assert.match(el.innerHTML, /data-gd-panel="queued"(?![^>]*hidden)/);
  assert.match(el.innerHTML, /data-gd-panel="attending"[^>]*hidden/);
});

test("a roster movement points to its destination without switching tabs", () => {
  const { season, game } = fixture();
  const el = makeElement();
  el.dataset.gdActiveTab = "attending";
  const token = markGameDetailChange(el, "absent", ["林書妤"]);

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.equal(el.dataset.gdActiveTab, "attending", "the reader stays on the chosen group");
  assert.match(el.innerHTML, /gd-tab just-changed roster-change-pending/);
  assert.match(
    el.innerHTML,
    /att-row absent just-changed roster-change-pending roster-row-entering/
  );

  renderGameDetail(el, season, game, { viewerName: "周安" });
  assert.doesNotMatch(el.innerHTML, /just-changed/, "the cue is consumed after one render");

  assert.equal(completeGameDetailChange(el, token), true);
  renderGameDetail(el, season, game, { viewerName: "周安" });
  assert.match(el.innerHTML, /gd-tab just-changed roster-change-complete/);
  assert.match(el.innerHTML, /att-row absent just-changed roster-change-complete/);
});

test("an older roster response cannot complete a newer movement", () => {
  const el = makeElement();
  const older = markGameDetailChange(el, "absent", ["林書妤"]);
  const newer = markGameDetailChange(el, "attending", ["林書妤"]);

  assert.equal(completeGameDetailChange(el, older), false);
  assert.equal(completeGameDetailChange(el, newer), true);
});

test("a substitute result moves every affected person in the local roster", () => {
  const { season, game } = fixture();
  season.games = [game];
  const result = { id: 901, player_id: 99, displaced_player_id: 8 };

  const moved = applySubstituteLocally(season, game.id, 101, result, {
    name: "新代打",
    gender: "female",
  });

  assert.equal(moved.displacedName, "Momo");
  assert.deepEqual(
    game.confirmed_drop_ins.map((item) => item.player_name),
    ["Jason", "新代打"]
  );
  assert.deepEqual(
    game.waitlist_entries.map((item) => item.player_name),
    ["Momo", "芷若"]
  );
  assert.equal(game.absences.find((item) => item.id === 101).covered_by, "新代打");
});

test("a manual promotion swaps the two rows locally without overfilling", () => {
  const { season, game } = fixture();
  season.games = [game];

  const moved = promoteWaitlistLocally(season, game.id, 300, 201, {
    player_id: 7,
    drop_in_id: 902,
  });

  assert.deepEqual(moved, { promoted: "芷若", replaced: "Momo" });
  assert.deepEqual(
    game.confirmed_drop_ins.map((item) => item.player_name),
    ["Jason", "芷若"]
  );
  assert.deepEqual(
    game.waitlist_entries.map((item) => item.player_name),
    ["Momo"]
  );
});

test("an automatic promotion fills a cancelled signup without a blank roster", () => {
  const { season, game } = fixture();
  season.games = [game];
  game.waitlist_entries[0].player_id = 7;
  game.confirmed_drop_ins = game.confirmed_drop_ins.filter((item) => item.player_id !== 8);

  const promoted = applyAutomaticPromotionLocally(season, game.id, 7, null);

  assert.equal(promoted, "芷若");
  assert.deepEqual(
    game.confirmed_drop_ins.map((item) => item.player_name),
    ["Jason", "芷若"]
  );
  assert.deepEqual(game.waitlist_entries, []);
});

test("a tab that no longer makes sense falls back to who's playing", () => {
  const { season, game } = fixture();
  const el = makeElement();
  el.dataset.gdActiveTab = "nonsense";

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.equal(el.dataset.gdActiveTab, "attending");
});

test("only the organizer is offered 遞補 on a queued person", () => {
  // Choosing who comes off the queue overrides the queue's own order,
  // so it is the organizer's call and nobody else's — a member opening
  // the same sheet must not see the button at all.
  const { season, game } = fixture();
  const asMember = makeElement();
  const asOrganizer = makeElement();

  renderGameDetail(asMember, season, game, { viewerName: "周安", onLeaveWaitlist() {} });
  renderGameDetail(asOrganizer, season, game, {
    viewerName: "周安",
    onLeaveWaitlist() {},
    onPromoteFromWaitlist() {},
  });

  assert.doesNotMatch(asMember.innerHTML, /data-promote-waitlist/);
  assert.match(asOrganizer.innerHTML, /data-promote-waitlist="300"/);
});

// 代打 and 臨打 are different things. A drop-in who signed themselves up
// covers nobody in particular — the FIFO match that refunds an absence is
// a money rule, not an arrangement between two people, and showing it as
// one would tell members a stranger was "their" substitute.
test("somebody who signed themselves up is 臨打, not anybody's 代打", () => {
  const { season, game } = fixture();
  game.confirmed_drop_ins = [
    { id: 200, player_id: 9, player_name: "Momo", gender: "male", covering: null, linked: false },
  ];
  game.absences = [{ id: 100, player_name: "林書妤", covered_by: null, filled_by: "Momo" }];
  const el = makeElement();

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.match(el.innerHTML, /臨打/);
  assert.doesNotMatch(el.innerHTML, /代 林書妤/, "he agreed to no such thing");
  // Named, because "who took my slot" is the first thing asked — but
  // 已補上, not 代打: he was never asked to stand in for her.
  assert.match(el.innerHTML, /Momo 已補上/);
  assert.doesNotMatch(el.innerHTML, /Momo 代打/);
});

test("an absence nobody is filling is still a gap", () => {
  const { season, game } = fixture();
  game.confirmed_drop_ins = [];
  game.absences = [{ id: 100, player_name: "林書妤", covered_by: null, filled_by: null }];
  const el = makeElement();

  renderGameDetail(el, season, game, { viewerName: "周安" });

  assert.match(el.innerHTML, /缺額/);
  assert.doesNotMatch(el.innerHTML, /已補上/);
});

test("a member is only offered the signups that are theirs to undo", () => {
  // The member screen is not the place to take somebody else off the
  // list. The server refuses it too — see tests/api/test_permissions.py.
  const { season, game } = fixture();
  game.confirmed_drop_ins = [
    { id: 200, player_id: 9, player_name: "我的客人", covering: null, signed_up_by_me: true },
    { id: 201, player_id: 8, player_name: "別人的客人", covering: null, signed_up_by_me: false },
  ];
  const el = makeElement();

  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onRemoveDropIn() {},
    canRemoveDropIn: (d) => d.signed_up_by_me === true,
  });

  assert.match(el.innerHTML, /data-remove-drop-in="200"/);
  assert.doesNotMatch(el.innerHTML, /data-remove-drop-in="201"/);
});

test("the management screen is offered all of them", () => {
  const { season, game } = fixture();
  const el = makeElement();

  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onRemoveDropIn() {},
    canRemoveDropIn: () => true,
  });

  assert.match(el.innerHTML, /data-remove-drop-in="200"/);
  assert.match(el.innerHTML, /data-remove-drop-in="201"/);
});

test("a tap is never swallowed while an earlier change is in flight", () => {
  // The first attempt at fixing the interleaving locked the buttons
  // until each change came back, and that is what "按了沒反應" was: the
  // screen had already updated optimistically, so the next tap looked
  // like it should work and silently did nothing. The person is never
  // blocked; the requests queue instead.
  const { season, game } = fixture();
  const el = makeElement();
  const calls = [];
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onRecordAbsence: (name) => {
      calls.push(name);
      return new Promise(() => {}); // never settles: still in flight
    },
  });
  const tap = () =>
    el.onclick({
      target: {
        closest: (s) => (s === "[data-mark-absent]" ? { dataset: { markAbsent: "阿Joy" } } : null),
      },
    });

  tap();
  tap();

  assert.equal(calls.length, 2, "both taps reached the page");
});

test("a full game offers who to swap out as tappable names", () => {
  // The first version put a numbered list in a prompt() and asked for a
  // digit. Same picker rows as everything else on this screen now.
  const { season, game } = fixture();
  season.capacity = 4; // 2 members playing + 2 drop-ins = full
  const el = makeElement();

  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onPromoteFromWaitlist() {},
  });

  assert.match(el.innerHTML, /data-swap-form="300"/);
  assert.match(el.innerHTML, /data-swap-in="300"[^>]*data-swap-out="200"/);
  assert.match(el.innerHTML, /data-swap-out="201"/);
  assert.doesNotMatch(el.innerHTML, /輸入.*編號/, "no numbers to type");
});

test("a game with room promotes straight away, with nobody to choose", () => {
  const { season, game } = fixture();
  season.capacity = 18; // plenty of room
  const el = makeElement();

  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onPromoteFromWaitlist() {},
  });

  assert.match(el.innerHTML, /data-promote-waitlist="300"/);
  assert.doesNotMatch(el.innerHTML, /data-swap-form/, "nothing to swap out");
});

test("遞補 and 移除 are separate ids on the same queued person", () => {
  // Both controls sit on one row, and the two tables have overlapping
  // id sequences — routing either through the other's handler acts on
  // whoever happens to hold that number.
  const { season, game } = fixture();
  const el = makeElement();
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onLeaveWaitlist() {},
    onPromoteFromWaitlist() {},
    onRemoveDropIn() {},
  });

  assert.match(el.innerHTML, /data-promote-waitlist="300"/);
  assert.match(el.innerHTML, /data-remove-waitlist="300"/);
  assert.doesNotMatch(el.innerHTML, /data-remove-drop-in="300"/);
});

test("a queued person gets 移除 only where the viewer may take them out", () => {
  const { season, game } = fixture();
  const el = makeElement();

  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onLeaveWaitlist() {},
    canLeaveWaitlist: (w) => w.id !== 300,
  });

  assert.doesNotMatch(el.innerHTML, /data-remove-waitlist="300"/);
});

// acPill and isGameFull moved out of member.html so the organizer's
// sheet reports the same facts about the same game.
test("the air conditioning surcharge is per person, and only when it ran", () => {
  const { acPill } = load();
  const season = { ac_surcharge: "540", capacity: 18 };

  assert.match(acPill(season, { air_conditioned: true }), /\+\$30/);
  assert.equal(acPill(season, { air_conditioned: false }), "");
  assert.equal(
    acPill({ ac_surcharge: "0", capacity: 18 }, { air_conditioned: true }),
    "",
    "a season that doesn't charge for it says nothing"
  );
});

test("a game is full when the people expected reach the cap", () => {
  const { isGameFull } = load();
  const season = { members: new Array(18), capacity: 18 };
  const empty = { absences: [], confirmed_drop_ins: [] };

  assert.equal(isGameFull(season, empty), true);
  assert.equal(isGameFull(season, { absences: [{}], confirmed_drop_ins: [] }), false);
  assert.equal(
    isGameFull(season, { absences: [{}], confirmed_drop_ins: [{}] }),
    true,
    "a substitute fills the slot the absence opened"
  );
});

test("every kind of row is built from the same slots", () => {
  // The rows came out visibly different heights next to each other. The
  // cause was the note: as a flex child of the row it was blockified, so
  // its vertical padding counted toward the row's height, while the 訪客
  // tag inline in the same place cost nothing. Measured at 57px against
  // its neighbours' 46px, with the note sitting 9px off the controls.
  // It is inline inside the name now, and this pins the structure that
  // depends on.
  const { season, game } = fixture();
  const el = makeElement();
  renderGameDetail(el, season, game, {
    viewerName: "周安",
    onRecordAbsence() {},
    onCancelAbsence() {},
    onRemoveDropIn() {},
    onLeaveWaitlist() {},
  });

  const rows = el.innerHTML.split('<div class="att-row').slice(1);
  assert.ok(rows.length >= 4, "member, drop-in, absent and queued rows all present");

  for (const row of rows) {
    const seg = row.split('<div class="att-row')[0];
    const kind = /^[^"]*/.exec(seg)[0].trim() || "member";
    for (const slot of ["att-num", "avatar sm", "att-name", "att-who", "roster-note"]) {
      assert.ok(seg.includes(`class="${slot}`), `${kind} row is missing ${slot}`);
    }
    const note = /class="att-note/.test(seg);
    if (note) {
      const noteAt = seg.indexOf('class="att-note');
      const nameEnd = seg.indexOf("</span>", seg.indexOf('class="roster-note'));
      assert.ok(
        noteAt < seg.indexOf('class="roster-note'),
        `${kind}: the note must sit inside the name, before the controls`
      );
      assert.ok(nameEnd > 0);
    }
  }
});

test("only the person's name gives way when a row runs out of room", () => {
  // Truncating the whole name element ate the 代打 note beside it and
  // left a blank pill, so the truncation is on the name alone.
  const { season, game } = fixture();
  const el = makeElement();
  renderGameDetail(el, season, game, {});
  assert.match(el.innerHTML, /<span class="att-who">/);
});

// seasonHasStarted draws the line the roster rules are
// built on: free and silent before the first game, a confirmation after
// — see organizer-members.html's promoteFromPool, addGuest, removeMember.
const { seasonHasStarted } = load();

// describeDate compares against local midnight, not UTC, so these build
// "today ± n days" the same way rather than through toISOString (UTC) —
// which is exactly the mismatch that made this flaky in the first place.
function localDateOffsetBy(days) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

test("a season with no games hasn't started", () => {
  assert.equal(seasonHasStarted({ games: [] }), false);
});

test("a season whose first game is in the future hasn't started", () => {
  assert.equal(seasonHasStarted({ games: [{ date: localDateOffsetBy(7) }] }), false);
});

test("a season whose first game already happened has started", () => {
  assert.equal(seasonHasStarted({ games: [{ date: localDateOffsetBy(-7) }] }), true);
});

test("today's game does not count as started yet", () => {
  assert.equal(seasonHasStarted({ games: [{ date: localDateOffsetBy(0) }] }), false);
});

test("only the first game in the list decides it, whatever comes later", () => {
  const past = localDateOffsetBy(-7);
  const future = localDateOffsetBy(7);
  assert.equal(seasonHasStarted({ games: [{ date: past }, { date: future }] }), true);
  assert.equal(seasonHasStarted({ games: [{ date: future }, { date: past }] }), false);
});

// A settled season is closed to everybody, the organizer included. The
// server refuses every one of these (routes._require_season_open); this
// is the half that keeps them off the screen, because offering an action
// and then explaining why it failed is a worse app than not offering it.
function renderSettled(options = {}) {
  const { season, game } = fixture();
  season.settled_at = "2026-09-20T10:00:00";
  const el = makeElement();
  renderGameDetail(el, season, game, { viewerName: "周安", ...options });
  return el.innerHTML;
}

const ALL_ACTIONS = {
  onAddDropIn: () => {},
  onAssignSubstitute: () => {},
  onCancelAbsence: () => {},
  onCancelSubstitute: () => {},
  onLeaveWaitlist: () => {},
  onPromoteFromWaitlist: () => {},
  onRecordAbsence: () => {},
  onRemoveDropIn: () => {},
};

// Every control on the sheet is wired through one of these attributes —
// see the click handler at the bottom of renderGameDetail. The three tab
// buttons are deliberately not among them: a settled season is still
// worth reading, and 出席 / 請假 / 候補 only change which list is shown.
const ACTION_ATTRIBUTES = [
  "data-mark-absent",
  "data-undo-absence",
  "data-toggle-sub",
  "data-confirm-sub",
  "data-cancel-sub",
  "data-remove-drop-in",
  "data-remove-waitlist",
  "data-promote-waitlist",
  "data-swap-out",
];

test("a settled season's sheet offers no way to change anything", () => {
  const open = render(ALL_ACTIONS);
  const settled = renderSettled(ALL_ACTIONS);

  // The fixture really does produce controls when the season is open —
  // otherwise this would pass against a sheet that draws nothing at all.
  const offered = ACTION_ATTRIBUTES.filter((attr) => open.includes(attr));
  assert.ok(offered.length >= 4, `the open season must have controls to lose: ${offered}`);

  const left = ACTION_ATTRIBUTES.filter((attr) => settled.includes(attr));
  assert.deepEqual(left, [], "a closed season's sheet is a list, not a form");
});

test("a settled season's sheet can still be read", () => {
  // Read-only, not blank. The tabs stay, and so does everybody's name.
  const settled = renderSettled(ALL_ACTIONS);

  assert.match(settled, /data-gd-tab="queued"/);
  assert.match(settled, /Jason/);
  assert.match(settled, /芷若/);
});

test("a settled season's sheet says why it is read-only", () => {
  assert.match(renderSettled(ALL_ACTIONS), /本季已結算/);
});

test("the settled notice outranks the change-deadline one", () => {
  // Both are true of a settled season's past games, and "the deadline
  // passed for this game" reads as though next week's is still open.
  const { season, game } = fixture();
  season.settled_at = "2026-09-20T10:00:00";
  game.locked = true;
  const el = makeElement();
  renderGameDetail(el, season, game, { viewerName: "周安", ...ALL_ACTIONS });

  assert.match(el.innerHTML, /本季已結算/);
  assert.doesNotMatch(el.innerHTML, /已過更動期限/);
});

test("an open season is untouched by any of this", () => {
  const html = render(ALL_ACTIONS);
  assert.ok(html.includes("<button"));
  assert.doesNotMatch(html, /本季已結算/);
});
