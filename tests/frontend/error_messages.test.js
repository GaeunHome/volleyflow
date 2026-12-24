// The backend's HTTPException details are deliberately English (see
// the project's language policy); translateApiError is the one place that
// puts the reader-facing reason in Chinese, so every toast(prefix +
// e.message) call site gets it for free rather than needing forty raise
// sites individually rewritten. See its own doc comment in js/common/ for
// why this is a curated table rather than backend error codes.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness.js");

const { translateApiError } = load();

function isChinese(text) {
  return /[一-鿿]/.test(text);
}

// Every one of these is a literal detail string this project's own
// routes.py actually raises — see the grep this table was built from.
// If a raise site's wording changes, this is what should catch it: not
// matching any more falls back to the "操作失敗（…）" wrapper, which
// still contains English but no longer speaks Chinese *about* it.
const KNOWN_MESSAGES = [
  "Cannot link players with records in another club",
  "Payment token is already in use",
  "Payment season does not match the game",
  "A game's venue cost would be negative",
  "Season venue cost exceeds the storage limit",
  "Season fee exceeds the storage limit",
  "Already a member of this club",
  "Already a member of this season",
  "Not a member of this club",
  "Not a member of this season",
  "Player is not a member of this club",
  "Player is not a fixed member of this game's season",
  "You are not a member of this club",
  "Only this club's organizer can do that",
  "This is the club's only organizer",
  "Still a fixed member of a season — remove them from that season first",
  "Still has money to settle with this club — settle it before removing them",
  "Still signed up for a game to come — cancel that signup first",
  "That player isn't on court for that game",
  "You can only do that for yourself, unless you're the organizer",
  "You can only list your own clubs",
  "You can only rename yourself, or someone you added who has no account",
  "You can only set your own gender",
  "That person has their own account — they need to sign themselves up",
  "Those are the same player",
  "阿凱 is already signed up for this game",
  "That player is already signed up for this game",
  "阿凱 is already on the waitlist for this game",
  "阿凱 is a fixed member of this season — no need to sign up",
  "阿凱 is a fixed member of this season and is already expected — they can't stand in for somebody else",
  "This player already has an absence recorded for this game",
  "This absence was cancelled",
  "Already cancelled",
  "Past this season's change deadline for this game",
  // Copied from what seasons.py raises, not paraphrased: an example that
  // matches neither the API nor the pattern tests nothing.
  "No room for another member on 2026-08-18, and there is no drop-in to move back to the waitlist.",
  "19 fixed members is more than the capacity of 18",
  "Can't lower capacity to 5 — 8 people are already on the roster or on a game's court",
  "This game is full (18) and everyone in it was personally arranged — cancel one of them first.",
  "This game is full (18). Name who comes out, or raise the capacity first.",
  "That roster entry is already linked to a LINE account",
  "That player has no LINE account to link",
  "That LINE account already has ledger entries of its own — remove the duplicate roster entry instead",
  "The game on 2026-10-06 has been played — record whether the air conditioning ran on the night instead",
  "Season is already settled — venue cost can't change now",
  "Season is already settled",
  "Season already settled",
  "Duplicate player in settlement cash",
  "Settlement balance changed; reload and try again",
  "This season is settled — its books can't be deleted",
  "A season in this club is settled — its books can't be deleted",
  "This season has payments recorded — it can't be deleted",
  "A season in this club has payments recorded — the club can't be deleted",
  "Season can be settled from 2026-12-02",
  "Season has ended",
  "The previous season is not settled",
  "Game on 2026-12-09 has an open slot",
  "That would make the season's venue cost negative",
  "No club with id 42",
  "No season with id 42",
  "No game with id 42",
  "No absence with id 42",
  "No drop-in with id 42",
  "No waitlist entry with id 42",
  "No player with id 42",
  "No player named 'Jason' in this club",
  "This club no longer exists",
  "Invite link not recognised",
  "Missing bearer token",
  "Invalid or expired LINE ID token",
  "No player identified for this LINE account yet",
  "Name can't be empty",
  "Problem reporting isn't configured yet",
  "Nothing to report",
  "Couldn't send the report — please tell the organizer directly",
  "Screenshot is too large",
  "Screenshot isn't valid base64",
  "Screenshot must be a PNG, JPEG or WebP",
  "No such screenshot",
  "Game is already cancelled",
  "This season already has 18 fixed members for 18 slots. Raise the capacity or take somebody off the roster first.",
  "The developer overview isn't configured on this server",
  "Only the developer can read this",
  "A night is read with its club",
  "Reading reports isn't configured on this server",
  "Only the developer can read reports",
  "Already asked to join — waiting for the organizer",
  "Both are down for the same game — sort that game out first",
  "Invite links aren't configured on this server",
  "No drop-in with id 42 in this game",
  "No such ledger entry",
  "Not waiting to be approved",
  "This club already has a member named '小明'",
  "Only a name typed in by hand can be merged into someone else",
  "Only a payment or refund can be undone",
  "Pick two different people to merge",
  "Season is not settled",
  "That date has already been and gone",
  "That payment has already been undone",
  "That would make the season's venue cost negative — check the air-conditioning surcharge",
  "That would make the season's venue cost negative — check the amount against the season's total",
  "This game is cancelled, so it cannot be moved",
  "This game is cancelled, so its roster cannot change",
  "This season already has a game on that date",
  "This settlement has already been undone",
  "Waiting for the organizer to approve you",
  "阿凱 is no longer in this club",
  // A typo in a 冷氣場次 correction: a date that names no game.
  "No game on 2026-12-25 in this season",
  // Cash aimed at somebody who isn't in the season being settled.
  "Player 42 is not a member of this season",
  "LINE rejected this ID token",
  "LINE's verify response had no sub claim",
  "gender is required when signing up a new person",
  "player_name cannot be blank",
  "capacity cannot be cleared",
  "minimum_roster cannot be cleared",
  "change_deadline_hours cannot be cleared",
  "A value in the request is out of range",
  "total_venue_cost must be a whole-dollar amount",
  "ac_surcharge must be a whole-dollar amount",
  "total_games must be positive",
  "capacity must be positive",
  "ac_surcharge cannot be negative",
  "air conditioning and venue changes cost more than the whole venue bill — check ac_surcharge and venue_cost_deltas against total_venue_cost",
];

// isChinese alone is not enough: the fallback is 「操作失敗（…）」, which
// *is* Chinese, so every message would pass whether a pattern matched it
// or not. The fallback prefix is what tells a translation from a miss.
test("every known backend message translates to Chinese", () => {
  const untranslated = KNOWN_MESSAGES.filter((msg) => {
    const out = translateApiError(msg);
    return out.startsWith("操作失敗（") || !isChinese(out);
  });
  assert.deepEqual(untranslated, [], "these fell through to the English fallback");
});

test("a name interpolated into the message survives translation", () => {
  const out = translateApiError("阿凱 is already signed up for this game");
  assert.match(out, /阿凱/);
});

test("numbers interpolated into a capacity message survive translation", () => {
  const out = translateApiError("19 fixed members is more than the capacity of 18");
  assert.match(out, /19/);
  assert.match(out, /18/);
});

test("an unrecognised message still reads as Chinese, with the reason kept", () => {
  const out = translateApiError("Something nobody has ever seen before");
  assert.match(out, /操作失敗/);
  assert.match(out, /Something nobody has ever seen before/);
});

test("no detail at all doesn't throw", () => {
  assert.doesNotThrow(() => translateApiError(undefined));
  assert.doesNotThrow(() => translateApiError(null));
  assert.doesNotThrow(() => translateApiError(""));
});

test("postJson exposes both the translated and the raw message", async () => {
  const { postJson } = load();
  globalThis.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ detail: "Already a member of this season" }),
  });
  await assert.rejects(postJson("http://api", "/clubs/1/join", {}), (err) => {
    assert.match(err.message, /已經是這裡的成員了/);
    assert.equal(err.rawMessage, "Already a member of this season");
    return true;
  });
});

test("deleteJson exposes both the translated and the raw message", async () => {
  const { deleteJson } = load();
  globalThis.fetch = async () => ({
    ok: false,
    status: 400,
    json: async () => ({ detail: "Season is already settled" }),
  });
  await assert.rejects(deleteJson("http://api", "/seasons/1/members/1"), (err) => {
    assert.match(err.message, /已結算/);
    assert.equal(err.rawMessage, "Season is already settled");
    return true;
  });
});

test("somebody picked from the list who has left the club is named, in Chinese", () => {
  const out = translateApiError("朋友丙 is no longer in this club");
  assert.equal(out, "「朋友丙」已經不在這個球隊了，請直接輸入名字報名");
});

test("a refused form reads as Chinese, not as an object", async () => {
  const { postJson } = load();
  globalThis.fetch = async () => ({
    ok: false,
    status: 422,
    json: async () => ({
      detail: [
        { type: "value_error", loc: ["body"], msg: "Value error, player_name cannot be blank" },
      ],
    }),
  });
  await assert.rejects(postJson("http://api", "/drop-ins", {}), (err) => {
    assert.equal(err.message, "名字不能空白");
    assert.equal(err.status, 422);
    return true;
  });
});

test("a refused form with no known reason still reads as Chinese", () => {
  const out = translateApiError([
    {
      type: "greater_than_equal",
      loc: ["body", "capacity"],
      msg: "Input should be greater than or equal to 1",
    },
  ]);
  assert.equal(out, "送出的資料格式不正確，請檢查後再送出");
});

test("several known form reasons are each translated once", () => {
  const out = translateApiError([
    { msg: "Value error, player_name cannot be blank" },
    { msg: "Value error, gender is required when signing up a new person" },
    { msg: "Value error, player_name cannot be blank" },
  ]);
  assert.equal(out, "名字不能空白；新增的人需選擇性別");
});

for (const [write, call] of [
  ["postJson", ({ postJson }) => postJson("http://api", "/drop-ins", {})],
  ["deleteJson", ({ deleteJson }) => deleteJson("http://api", "/drop-ins/1")],
  ["getJsonSWR", ({ getJsonSWR }) => getJsonSWR("http://api/seasons/1", () => {})],
]) {
  test(`${write} without a connection says so in Chinese`, async () => {
    const page = load();
    // Safari's wording, which is not Chrome's "Failed to fetch".
    globalThis.fetch = async () => {
      throw new TypeError("Load failed");
    };
    await assert.rejects(call(page), (err) => {
      assert.equal(err.message, "無法連線，請確認網路後再試");
      assert.equal(err.status, undefined);
      return true;
    });
  });

  test(`${write} after a server error reads as Chinese without a status text`, async () => {
    const page = load();
    // HTTP/2 has no status text, and a crash answers with plain text.
    globalThis.fetch = async () => ({
      ok: false,
      status: 500,
      statusText: "",
      json: async () => {
        throw new SyntaxError("Unexpected token I");
      },
    });
    await assert.rejects(call(page), { message: "伺服器暫時無法回應，請稍後再試" });
  });
}

test("a failed read gives the server's reason", async () => {
  const { getJsonSWR } = load();
  globalThis.fetch = async () => ({
    ok: false,
    status: 400,
    statusText: "",
    json: async () => ({ detail: "The previous season is not settled" }),
  });
  await assert.rejects(
    getJsonSWR("http://api/seasons/1/fee-notice", () => {}),
    {
      message: "上一季結算後可發送繳費通知",
    }
  );
});
