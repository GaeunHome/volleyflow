// Reads must never undo a change the person has already made. A refresh
// fired at once could overtake the next change still in the write queue
// and paint the earlier roster back. Two rules prevent it, both tested
// here: a refresh goes through the same queue as the writes, and a
// renderer refuses an answer that left before the latest local change.

const test = require("node:test");
const assert = require("node:assert/strict");
const {
  installGlobals,
  load,
  loadSignedIn,
  makeElement,
  scriptsOf,
  sourceOf,
} = require("./harness.js");

const tick = () => new Promise((r) => setTimeout(r, 0));
const after = (ms) => new Promise((r) => setTimeout(r, ms));

test("test_rapid_leave_and_undo_keeps_the_roster_within_capacity", async () => {
  const { elements } = installGlobals();
  globalThis.location.hostname = "localhost";
  const backdrop = globalThis.document.getElementById("game-sheet-backdrop");
  backdrop.querySelector = () => makeElement();
  const scripts = scriptsOf("organizer.html").map(sourceOf);
  const page = new Function(
    "season",
    "request",
    `${scripts.slice(0, -1).join("\n")}
     initLiffIdentity = () => new Promise(() => {});
     postJson = request;
     toast = () => {};
     ${scripts.at(-1)}
     currentSeason = season;
     selectGame(season.games[0].id);
     loadDashboard = async () => {};
     return { recordAbsenceFor, cancelAbsenceFor, enqueueRequest, expectedAttendance };`
  );

  const names = [
    "Jason",
    "林書妤",
    "Momo",
    "WenChiao",
    "Kevin",
    "Nathan",
    "Lorenzo",
    "阿Joy",
    "翔",
    "芷若",
    "詠晴",
    "胖虎",
    "承恩",
    "俊宏",
    "冠廷",
    "品妍",
    "宗翰",
    "周恆",
  ];
  const absent = names[1];
  const guest = "小明";
  const game = {
    id: 1,
    date: "2031-01-07",
    status: "scheduled",
    absences: [{ id: 12, player_name: absent, covered_by: guest, filled_by: guest }],
    confirmed_drop_ins: [{ id: 20, player_id: 30, player_name: guest, covering: absent }],
    waitlist_entries: [],
  };
  const season = { id: 1, capacity: 18, members: names.map((name) => ({ name })), games: [game] };
  const requests = [];
  let releaseFirstWrite;
  const firstWrite = new Promise((resolve) => {
    releaseFirstWrite = resolve;
  });
  const { recordAbsenceFor, cancelAbsenceFor, enqueueRequest, expectedAttendance } = page(
    season,
    async (_apiBase, path) => {
      requests.push(path);
      if (requests.length === 1) await firstWrite;
      return { id: 100 + requests.length, released_player_id: null, promoted_from_waitlist: null };
    }
  );
  const recordFirst = () => {
    const button = /data-mark-absent="([^"]+)"/.exec(elements["game-detail"].innerHTML);
    return recordAbsenceFor(button[1]);
  };
  const undoFirst = () => {
    const button = /data-undo-absence="(-?\d+)"/.exec(elements["game-detail"].innerHTML);
    return cancelAbsenceFor(Number(button[1]));
  };
  const pending = [recordFirst()];
  await tick();
  assert.deepEqual(requests, ["/absences"]);
  pending.push(undoFirst(), recordFirst(), undoFirst());
  const playing = expectedAttendance(season, game);
  assert.ok(playing <= season.capacity, `the page puts ${playing} people on an 18-person court`);
  assert.match(elements["hero-wrap"].innerHTML, /class="count-big full">18<\/span>/);
  assert.equal(game.absences.length, 1, "undo clears only the selected absence");

  pending.push(recordFirst());
  const secondLeave = game.absences.find((row) => row.player_name === names[0]);
  pending.push(cancelAbsenceFor(secondLeave.id));
  releaseFirstWrite();
  await Promise.all(pending);
  await enqueueRequest(() => {});
  assert.deepEqual(requests, [
    "/absences",
    "/absences/12/cancel",
    "/absences",
    "/absences/101/cancel",
    "/absences",
    "/absences/105/cancel",
  ]);
});

test("a refresh waits for every change already queued", async () => {
  const { coalescedRefresh, enqueueRequest } = load();
  const order = [];
  let releaseWrite;
  const write = new Promise((r) => {
    releaseWrite = r;
  });

  enqueueRequest(async () => {
    await write;
    order.push("write");
  });
  const refresh = coalescedRefresh(async () => {
    order.push("read");
  });
  refresh();
  releaseWrite();
  await after(20);

  assert.deepEqual(order, ["write", "read"], "the read must not overtake the write");
});

test("asking twice while one is still queued only reads once", async () => {
  const { coalescedRefresh, enqueueRequest } = load();
  let reads = 0;
  let releaseWrite;
  const write = new Promise((r) => {
    releaseWrite = r;
  });
  enqueueRequest(() => write);

  const refresh = coalescedRefresh(async () => {
    reads += 1;
  });
  refresh();
  refresh();
  refresh();
  releaseWrite();
  await after(20);

  assert.equal(reads, 1, "the queued read hasn't started, so it will see everything");
});

test("a change after the read has finished gets a read of its own", async () => {
  const { coalescedRefresh } = load();
  let reads = 0;
  const refresh = coalescedRefresh(async () => {
    reads += 1;
  });

  refresh();
  await after(20);
  refresh();
  await after(20);

  assert.equal(reads, 2);
});

test("a read that fails doesn't stop the next one", async () => {
  const { coalescedRefresh } = load();
  let reads = 0;
  const refresh = coalescedRefresh(async () => {
    reads += 1;
    throw new Error("offline");
  });

  refresh();
  await after(20);
  refresh();
  await after(20);

  assert.equal(reads, 2, "busy must be released even when the read threw");
});

test("changing the screen locally moves the revision on", async () => {
  const { optimisticRunner, localRevision } = load();
  const state = { n: 0 };
  const run = optimisticRunner({
    getState: () => state,
    setState: () => {},
    repaint: () => {},
  });

  const before = localRevision();
  await run(
    (s) => {
      s.n = 1;
    },
    async () => ({}),
    "failed: "
  );

  assert.ok(localRevision() > before, "a read in the air is now out of date");
});

test("rolling a failed change back moves the revision on again", async () => {
  const { optimisticRunner, localRevision } = load();
  const state = { n: 0 };
  const run = optimisticRunner({
    getState: () => state,
    setState: (s) => {
      state.n = s.n;
    },
    repaint: () => {},
  });

  await run(
    (s) => {
      s.n = 1;
    },
    async () => {
      throw new Error("no");
    },
    "failed: "
  );
  const afterRollback = localRevision();
  await tick();

  assert.equal(state.n, 0, "the screen goes back to what the server still believes");
  assert.ok(afterRollback >= 2, "the rollback is itself a local change");
});

test("a renderer can tell an answer is older than the screen", async () => {
  // How every loadSeason/loadDashboard/loadMembers guards itself: note
  // the revision when the read sets off, compare when it lands.
  const { optimisticRunner, localRevision } = load();
  const state = { n: 0 };
  const run = optimisticRunner({
    getState: () => state,
    setState: () => {},
    repaint: () => {},
  });

  const askedAt = localRevision();
  await run(
    (s) => {
      s.n = 1;
    },
    async () => ({}),
    "failed: "
  );

  assert.notEqual(localRevision(), askedAt, "so the answer is dropped, not painted");
});

test("recording and undoing leave keep the roster lists we already have", () => {
  // These three are the most-used writes in the app and none of them can
  // introduce, rename or remove anybody — so throwing away the club
  // roster and the guest list after each one was two round trips spent
  // re-reading something that could not have changed.
  const { keepsPeople } = load();

  assert.equal(keepsPeople("/absences"), true);
  assert.equal(keepsPeople("/absences/12/cancel"), true);
  assert.equal(keepsPeople("/waitlist/3/cancel"), true);
});

test("an ordinary change never mentions itself at all", async () => {
  // A write that lands in about a second needs no announcement — the
  // change is already on screen. At 450ms this appeared on nearly every
  // action and vanished ~300ms later: too brief to read, long enough to
  // notice, and reported as exactly that noise.
  const { beginPendingWrite, elements } = load();

  // Not even built: the element is created the moment it is first shown,
  // so "no element at all" is the strongest form of "said nothing".
  const isShown = () => {
    const el = elements["vf-pending"];
    return !!el && el.classList.contains("shown");
  };
  const settled = beginPendingWrite();
  await after(900);
  const shownDuringAnOrdinaryWrite = isShown();
  settled();
  await after(400);

  assert.equal(shownDuringAnOrdinaryWrite, false, "900ms is not worth a chip");
  assert.equal(isShown(), false);
});

test("a change still saving after a long wait says so", async () => {
  const { beginPendingWrite, elements } = load();

  const settled = beginPendingWrite();
  await after(1300);
  const shownWhileWaiting = elements["vf-pending"].classList.contains("shown");
  settled();

  assert.equal(shownWhileWaiting, true, "this is the state 請假 could never show on its button");
});

test("once shown it stays long enough to read, rather than blinking", async () => {
  // Hiding it the instant the write lands is what turned it into a
  // flash. A marker worth showing is worth showing for a moment.
  const { beginPendingWrite, elements } = load();

  const settled = beginPendingWrite();
  await after(1250);
  settled();
  await after(120);

  assert.equal(
    elements["vf-pending"].classList.contains("shown"),
    true,
    "still up, because it had only just appeared"
  );
  await after(700);
  assert.equal(elements["vf-pending"].classList.contains("shown"), false, "and then it goes");
});

test("two changes at once say it once, and only stop when both are done", async () => {
  const { beginPendingWrite, elements } = load();

  const first = beginPendingWrite();
  const second = beginPendingWrite();
  await after(1300);
  first();
  const stillShown = elements["vf-pending"].classList.contains("shown");
  second();

  assert.equal(stillShown, true, "the second one is still in the air");
});

test("releasing the same change twice doesn't unbalance the count", async () => {
  const { beginPendingWrite, elements } = load();

  const first = beginPendingWrite();
  const second = beginPendingWrite();
  first();
  first();
  await after(1300);
  const shown = elements["vf-pending"].classList.contains("shown");
  second();

  assert.equal(shown, true, "second is still outstanding; a double release must not hide it");
});

test("identifying yourself does not throw the response cache away", async () => {
  // It is the first request of every page load, and it changes nothing
  // any cached read returns. Clearing there emptied the cache before a
  // single cached read could be served, every time — measured at 1.9s to
  // first content on a warm load, against 0.56s once this stopped.
  const { postJson, getJsonSWR } = await loadSignedIn();
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ v: 1 }) });
  await getJsonSWR("/seasons/1", () => {});

  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ id: 7 }) });
  await postJson("http://api", "/players/identify", { id_token: "x" });

  const painted = [];
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ v: 1 }) });
  await getJsonSWR("/seasons/1", (d, meta) => painted.push(meta.fresh));
  assert.equal(painted[0], false, "the first paint must come from cache");
});

test("identifying yourself never presents as a pending save", async () => {
  // /players/identify is POST only because its LINE token belongs in a
  // request body. It must not show the global 儲存中… chip while opening
  // an otherwise untouched page.
  const { postJson, elements } = load();
  let answer;
  globalThis.fetch = () =>
    new Promise((resolve) => {
      answer = () => resolve({ ok: true, status: 200, json: async () => ({ id: 7 }) });
    });

  const identifying = postJson("http://api", "/players/identify", { id_token: "x" });
  await after(1300);
  const chip = elements["vf-pending"];
  assert.equal(!!chip && chip.classList.contains("shown"), false);
  answer();
  await identifying;
});

test("an ordinary write still throws the response cache away", async () => {
  const { postJson, getJsonSWR } = load();
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ v: 1 }) });
  await getJsonSWR("/seasons/1", () => {});

  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ id: 7 }) });
  await postJson("http://api", "/absences/1/substitute", {});

  const painted = [];
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ v: 1 }) });
  await getJsonSWR("/seasons/1", (d, meta) => painted.push(meta.fresh));
  assert.equal(painted[0], true, "nothing cached was left to paint from");
});

test("a write that changed nothing else needs no second round trip", () => {
  // Recording an absence answers with promoted_from_waitlist, cancelling
  // one with released_player_id. Both null means the optimistic update
  // is already exactly right, and the season re-read after it — 650ms
  // locally — is spent proving what the screen already shows.
  const { needsRefreshAfter } = load();

  assert.equal(needsRefreshAfter({ id: 1, promoted_from_waitlist: null }), false);
  assert.equal(needsRefreshAfter({ id: 1, released_player_id: null }), false);
});

test("a write that moved somebody else does need one", () => {
  const { needsRefreshAfter } = load();

  assert.equal(needsRefreshAfter({ id: 1, promoted_from_waitlist: 42 }), true);
  assert.equal(needsRefreshAfter({ id: 1, released_player_id: 42 }), true);
  assert.equal(needsRefreshAfter(null), true, "a failure is when certainty matters most");
});

test("anything that can introduce somebody drops the roster lists", () => {
  const { keepsPeople } = load();

  assert.equal(keepsPeople("/absences/12/substitute"), false, "names a new person");
  assert.equal(keepsPeople("/games/4/drop-ins"), false, "brings a guest");
  assert.equal(keepsPeople("/clubs/2/join"), false);
  assert.equal(keepsPeople("/players/7/gender"), false);
  assert.equal(keepsPeople("/drop-ins/9/cancel"), false, "may empty a guest list");
});
