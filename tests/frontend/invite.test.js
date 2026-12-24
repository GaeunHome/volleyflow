// Opening an invite link. A link that cannot be looked up right now is not
// an invalid one, and the page may reload before the invite is answered.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./harness.js");

const TOKEN = "12.abcdef0123456789abcd";
const KEPT = "vf_invite";
const ok = (body) => ({ ok: true, status: 200, json: async () => body });
const refused = (status) => ({ ok: false, status, json: async () => ({}) });
const INVITED = ok({ club_id: 12, club_name: "晴光館" });

const realTimeout = globalThis.setTimeout;
test.afterEach(() => {
  globalThis.setTimeout = realTimeout;
});

/** Lets everything already under way finish. */
async function quiet() {
  for (let i = 0; i < 60; i++) await new Promise((resolve) => setImmediate(resolve));
}

/** Opens the member page as somebody signed in, whose clubs are `clubs`
 * and whose invite lookup is answered by `invite`. `kept` is an invite
 * this tab was left with. */
async function open({ query = `&invite=${TOKEN}`, invite = INVITED, clubs = [], kept } = {}) {
  const asked = [];
  const page = load("member.html", {
    search: `?as=Veylo${query}`,
    before({ elements, makeSelect }) {
      globalThis.location.hostname = "localhost";
      if (kept) globalThis.sessionStorage.setItem(KEPT, kept);
      for (const id of ["club-picker", "season-picker"]) {
        elements[id] = Object.assign(makeSelect(), { addEventListener() {} });
      }
      globalThis.setTimeout = (fn) => {
        setImmediate(fn);
        return 0;
      };
      globalThis.fetch = async (url) => {
        asked.push(String(url));
        if (/\/invites\//.test(url)) return typeof invite === "function" ? invite() : invite;
        if (/\/players\/identify$/.test(url)) return ok({ id: 7, name: "Veylo" });
        if (/\/players\/7\/clubs$/.test(url)) return ok(clubs);
        if (/\/join$/.test(url)) return ok({});
        return refused(502);
      };
    },
  });
  await quiet();
  return { page, asked, hero: page.elements["hero-wrap"].innerHTML };
}

const kept = () => globalThis.sessionStorage.getItem(KEPT);

for (const [name, invite] of [
  ["a server error", refused(502)],
  [
    "no connection",
    () => {
      throw new TypeError("Failed to fetch");
    },
  ],
]) {
  test(`${name} while looking up an invite offers to reload, and keeps the invite`, async () => {
    const { hero } = await open({ invite });

    assert.match(hero, /連不上伺服器/);
    assert.match(hero, /重新載入/);
    assert.doesNotMatch(hero, /找不到這個球隊/);
    assert.equal(kept(), TOKEN);
  });
}

test("an invite the server does not recognise says so, and is not kept", async () => {
  const { hero } = await open({ invite: refused(404) });

  assert.match(hero, /找不到這個球隊/);
  assert.equal(kept(), null);
});

test("a reload before the invite is answered shows it again", async () => {
  const { hero } = await open({ query: "", kept: TOKEN });

  assert.match(hero, /加入「晴光館」？/);
});

test("an address that names a club is not overruled by an invite left over", async () => {
  const { asked } = await open({ query: "&club=3", kept: TOKEN });

  assert.ok(!asked.some((url) => /\/invites\//.test(url)));
});

test("asking to join answers the invite", async () => {
  const { page } = await open();
  assert.equal(kept(), TOKEN);

  await page.joinFromPrompt(true);

  assert.equal(kept(), null);
});

test("an invite to a club they are already in is not kept", async () => {
  await open({ clubs: [{ id: 12, name: "晴光館", role: "member", status: "active" }] });

  assert.equal(kept(), null);
});
