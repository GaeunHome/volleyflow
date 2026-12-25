// What the page does before it has anything to show.
//
// Every test here is a bug someone hit on a real phone: a spinner and a
// question on screen at the same time, "please open this in LINE" from
// someone who was logged in the whole time, and an invite link that
// quietly moved them to a different club. They share a cause — the boot
// path guessing at state it hasn't been told yet — so they're guarded
// together.

const test = require("node:test");
const assert = require("node:assert/strict");
const { load, pageScript, makeElement } = require("./harness.js");

test("a rejected token says to open it in LINE", () => {
  const { signInFailureHtml } = load();
  const html = signInFailureHtml(null);
  assert.match(html, /請用 LINE 開啟/);
  assert.doesNotMatch(html, /重新載入/, "there is nothing to retry");
});

test("on a laptop it says how to sign in there instead", () => {
  // "請用 LINE 開啟" is impossible advice on localhost — LINE can't open
  // it — and it is exactly what a page opened without ?as= showed.
  const { signInFailureHtml } = load();
  globalThis.location = { hostname: "localhost", search: "" };

  const html = signInFailureHtml(null);

  assert.match(html, /\?as=/);
  assert.doesNotMatch(html, /請用 LINE 開啟/);
});

test("a sleeping backend says so, and offers to try again", () => {
  // The bug: a free-tier cold start reported as a LINE login failure.
  // It sent people off to fix an account that was never broken.
  const { signInFailureHtml } = load();
  const html = signInFailureHtml(false);
  assert.match(html, /連不上伺服器/);
  assert.match(html, /重新載入/);
  assert.doesNotMatch(html, /請用 LINE 開啟/);
});

test("identify retries a cold start rather than giving up on the first try", async () => {
  const { initLiffIdentity } = load();
  globalThis.setTimeout = (fn) => fn(); // don't actually wait out the backoff
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    if (calls < 3) throw new Error("Failed to fetch");
    return { ok: true, json: async () => ({ id: 7, name: "周安" }) };
  };
  globalThis.liff = {
    init: async () => {},
    isLoggedIn: () => true,
    getIDToken: () => "tok",
    getProfile: async () => ({ displayName: "周安" }),
  };

  const identified = await initLiffIdentity("http://x", "liff-id");

  assert.equal(calls, 3);
  assert.deepEqual(identified, { id: 7, name: "周安" });
});

test("a backend that never answers reports a server failure, not a login one", async () => {
  const { initLiffIdentity } = load();
  globalThis.setTimeout = (fn) => fn();
  globalThis.fetch = async () => {
    throw new Error("Failed to fetch");
  };
  globalThis.liff = {
    init: async () => {},
    isLoggedIn: () => true,
    getIDToken: () => "tok",
    getProfile: async () => ({ displayName: "周安" }),
  };

  assert.equal(await initLiffIdentity("http://x", "liff-id"), false);
});

test("a rejected token is not retried three times over", async () => {
  const { initLiffIdentity } = load();
  globalThis.setTimeout = (fn) => fn();
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    return { ok: false, status: 401, statusText: "Unauthorized", json: async () => ({}) };
  };
  globalThis.liff = {
    init: async () => {},
    isLoggedIn: () => true,
    getIDToken: () => "tok",
    getProfile: async () => ({ displayName: "周安" }),
  };

  assert.equal(await initLiffIdentity("http://x", "liff-id"), null);
  assert.equal(calls, 1, "the server already answered; asking again says the same");
});

test("LINE being unavailable is not retried either", async () => {
  const { initLiffIdentity } = load();
  let identifyCalls = 0;
  globalThis.fetch = async () => {
    identifyCalls += 1;
    return { ok: true, json: async () => ({}) };
  };
  globalThis.liff = {
    init: async () => {
      throw new Error("no liff");
    },
    isLoggedIn: () => false,
  };

  assert.equal(await initLiffIdentity("http://x", "liff-id"), null);
  assert.equal(identifyCalls, 0);
});

test("an empty state can offer an action that isn't a link", () => {
  // 重新載入 has nowhere to navigate to — it's the same page.
  const { emptyStateHtml } = load();
  const html = emptyStateHtml("標題", "說明", { label: "重新載入", onclick: "location.reload()" });
  assert.match(html, /<button[^>]*onclick="location.reload\(\)"/);
  assert.match(html, /重新載入/);
  assert.doesNotMatch(html, /<a /);
});

test("an empty state with a link still renders a link", () => {
  const { emptyStateHtml } = load();
  const html = emptyStateHtml("標題", "說明", { label: "建立第一季", href: "x.html" });
  assert.match(html, /<a class="btn btn-primary" href="x.html"/);
});

// Joining and saying which kind of member you are is one decision, so
// nothing is actionable in between. The bug: the question was asked
// after landing in the app, with a ＋1 報名 button live underneath it.
const { viewingOnlyReason } = load("member.html");

test("not having answered yet is not a reason to block anyone", () => {
  // The regression this locks out: an organizer, and every member who
  // joined before the question existed, both carry a null here — and
  // were told "請先回答你是固定成員還是臨打" with no way past it.
  assert.equal(viewingOnlyReason({ role: "member", wants_fixed_membership: null }, false), null);
});

test("the organizer is never waiting on the organizer", () => {
  assert.equal(viewingOnlyReason({ role: "organizer", wants_fixed_membership: null }, false), null);
  assert.equal(viewingOnlyReason({ role: "organizer", wants_fixed_membership: true }, false), null);
});

test("a fixed member waiting on the roster is told exactly that", () => {
  const reason = viewingOnlyReason({ role: "member", wants_fixed_membership: true }, false);
  assert.match(reason, /等待管理員/);
});

test("being on the roster settles it, whatever the column says", () => {
  // Everyone added before the question existed has a null.
  for (const wants of [true, false, null]) {
    assert.equal(viewingOnlyReason({ role: "member", wants_fixed_membership: wants }, true), null);
  }
});

test("someone who said they're only a drop-in acts normally", () => {
  assert.equal(viewingOnlyReason({ role: "member", wants_fixed_membership: false }, false), null);
});

test("a non-member isn't blocked by this rule — the invite screen has them", () => {
  assert.equal(viewingOnlyReason(undefined, false), null);
});

// A cached page asks for its scripts by the stamps it was deployed with and
// is answered with the current files, so a page older than its scripts is a
// normal state, and a change living in the markup would stay invisible
// until the page expired. Its <meta> and its script URLs are equally old:
// only the build written into the scripts is new.
const stalePage = (sel) =>
  sel.includes("meta")
    ? { getAttribute: () => "aaaaaaaa" }
    : { getAttribute: () => "js/common/format.js?v=aaaaaaaa" };

test("a page whose markup is older than its scripts reloads itself", () => {
  const { assertFreshBuild } = load();
  const replaced = [];
  globalThis.location = {
    href: "https://x/organizer-settings.html",
    replace: (u) => replaced.push(u),
  };
  globalThis.document.querySelector = stalePage;

  assertFreshBuild("bbbbbbbb");

  assert.equal(replaced.length, 1);
  assert.match(replaced[0], /v=bbbbbbbb/);
});

test("a page already on the current build is left alone", () => {
  const { assertFreshBuild } = load();
  let replaced = 0;
  globalThis.location = { href: "https://x/a.html", replace: () => (replaced += 1) };
  globalThis.document.querySelector = stalePage;

  assertFreshBuild("aaaaaaaa");

  assert.equal(replaced, 0);
});

test("a mismatch that survives the reload doesn't loop forever", () => {
  // A missing meta or a half-finished deploy would otherwise refresh the
  // page over and over.
  const { assertFreshBuild } = load();
  let replaced = 0;
  globalThis.location = { href: "https://x/a.html", replace: () => (replaced += 1) };
  globalThis.document.querySelector = stalePage;

  assertFreshBuild("bbbbbbbb");
  assertFreshBuild("bbbbbbbb");
  assertFreshBuild("bbbbbbbb");

  assert.equal(replaced, 1);
});

test("a page served without the stamp is left alone", () => {
  // Opening the file locally, or before the deploy step adds the meta.
  const { assertFreshBuild } = load();
  let replaced = 0;
  globalThis.location = { href: "https://x/a.html", replace: () => (replaced += 1) };
  globalThis.document.querySelector = () => null;

  assertFreshBuild("bbbbbbbb");

  assert.equal(replaced, 0);
});

test("scripts as checked in carry no build, and compare nothing", () => {
  // The deploy writes the build into js/common/api.js; anywhere else
  // there is nothing to compare the page with.
  const { assertFreshBuild } = load();
  let replaced = 0;
  globalThis.location = { href: "https://x/a.html", replace: () => (replaced += 1) };
  globalThis.document.querySelector = stalePage;

  assertFreshBuild();

  assert.equal(replaced, 0);
});

// Dev login: a way to be somebody on a laptop, where there is no LIFF.
// Three locks, and these cover the one that lives in the browser — the
// other two are on the server (see tests/test_auth.py).
test("?as= only works on a laptop, never on the real site", () => {
  const { devIdentityName } = load();

  globalThis.location = { hostname: "localhost", search: "?as=周恆" };
  assert.equal(devIdentityName(), "周恆");

  globalThis.location = { hostname: "marksu1104.github.io", search: "?as=周恆" };
  assert.equal(devIdentityName(), null, "the shipped site must never offer this");
});

test("the identity sticks across pages without carrying the parameter", () => {
  const { devIdentityName } = load();
  globalThis.location = { hostname: "127.0.0.1", search: "?as=林書妤" };
  devIdentityName();

  globalThis.location = { hostname: "127.0.0.1", search: "" };
  assert.equal(devIdentityName(), "林書妤");
});

test("?as= with nothing after it drops the identity", () => {
  const { devIdentityName } = load();
  globalThis.location = { hostname: "localhost", search: "?as=周恆" };
  devIdentityName();

  globalThis.location = { hostname: "localhost", search: "?as=" };
  assert.equal(devIdentityName(), null);
});

test("a dev identity is sent as a token nothing else could produce", () => {
  // The server only accepts this shape, and only with an environment
  // variable production doesn't set.
  const { devIdentityName, authHeader } = load();
  globalThis.location = { hostname: "localhost", search: "?as=周恆" };
  devIdentityName();

  assert.equal(authHeader().Authorization, "Bearer dev:%E5%91%A8%E6%81%86");
});

test("with no dev identity the header is whatever LIFF gives", () => {
  const { authHeader } = load();
  globalThis.location = { hostname: "localhost", search: "" };
  globalThis.liff = { isLoggedIn: () => true, getIDToken: () => "real-token" };

  assert.equal(authHeader().Authorization, "Bearer real-token");
});

// Which server a page talks to. The bug: every page had the production
// URL written into it, so ?as= on a laptop sent a dev token to the live
// server — which rejects it, and would have written to the real club's
// books if it hadn't.
test("a page on a laptop talks to the local API", () => {
  const { apiBase } = load();
  globalThis.location = { hostname: "localhost", search: "" };

  assert.equal(apiBase(), "http://localhost:8000");
});

test("a page anywhere else talks to production", () => {
  const { apiBase } = load();
  for (const hostname of ["marksu1104.github.io", "liff.line.me"]) {
    globalThis.location = { hostname, search: "" };
    assert.equal(apiBase(), "https://volleyflow.onrender.com");
  }
});

test("a phone on the wifi talks to the laptop that served the page", () => {
  // Not "localhost" — on the phone, localhost is the phone, and every
  // request would go into a device running nothing. This is what makes
  // looking at a change on a real device possible.
  const { apiBase } = load();
  globalThis.location = { hostname: "192.168.1.101", search: "" };

  assert.equal(apiBase(), "http://192.168.1.101:8000");
});

test("a phone on the wifi is allowed to sign in as somebody", () => {
  // The symptom when it wasn't: the page loaded on the phone, decided it
  // was the real site, and bounced to the LINE login screen.
  const { devIdentityName } = load();
  globalThis.location = { hostname: "192.168.1.101", search: "?as=周恆" };

  assert.equal(devIdentityName(), "周恆");
});

test("every private range counts, and nothing outside them does", () => {
  const { isLocalDev } = load();
  const local = ["192.168.1.101", "10.0.0.5", "172.16.0.1", "172.31.255.254"];
  // 172.15 and 172.32 sit just outside the private block, and 11.x /
  // 193.168.x only look like the ones above.
  const public_ = ["172.15.0.1", "172.32.0.1", "11.0.0.5", "193.168.1.1", "8.8.8.8"];

  for (const h of local) {
    globalThis.location = { hostname: h, search: "" };
    assert.equal(isLocalDev(), true, `${h} is a private address`);
  }
  for (const h of public_) {
    globalThis.location = { hostname: h, search: "" };
    assert.equal(isLocalDev(), false, `${h} is not`);
  }
});

test("no page's script writes the production URL into itself", () => {
  // The guard that matters: apiBase() is only worth anything if every
  // page actually calls it. A page that hardcodes the URL again looks
  // fine locally right up until it silently edits live data.
  //
  // Only the script is checked. Each page also carries a <link
  // rel="preconnect"> to production, which stays: it opens the TLS
  // handshake before the first fetch — worth real time against a
  // free-tier backend — and sends nothing.
  const fs = require("node:fs");
  const path = require("node:path");
  const frontend = path.join(__dirname, "..", "..", "frontend");

  const offenders = fs
    .readdirSync(frontend)
    .filter((f) => f.endsWith(".html"))
    .filter((f) => pageScript(f).includes("onrender.com"));

  assert.deepEqual(offenders, [], "these must use apiBase() instead");
});

// "This is working": a control that waits on the network says so, stops
// taking taps, and lets go whatever happens. postJson/deleteJson apply
// the state themselves, so no call site can forget it.
test("a control that is waiting is disabled and marked busy", () => {
  const { markBusy } = load();
  const btn = makeElement();
  btn.tagName = "BUTTON";
  const added = [];
  btn.classList = { add: (c) => added.push(c), remove() {}, toggle() {}, contains: () => false };
  const attrs = {};
  btn.setAttribute = (k, v) => (attrs[k] = v);
  btn.removeAttribute = (k) => delete attrs[k];
  let fire;
  globalThis.setTimeout = (fn) => {
    fire = fn;
    return 1;
  };
  globalThis.clearTimeout = () => {};

  const done = markBusy(btn);

  assert.equal(btn.disabled, true, "no second tap can land");
  assert.equal(attrs["aria-busy"], "true");
  fire(); // the delay elapses
  assert.deepEqual(added, ["is-busy"]);
  done();
  assert.equal(btn.disabled, false, "and it always lets go again");
});

test("a fast action never flashes a spinner", () => {
  // The class only lands after a delay, so a 40ms request just happens.
  const { markBusy } = load();
  const btn = makeElement();
  const added = [];
  btn.classList = { add: (c) => added.push(c), remove() {}, toggle() {}, contains: () => false };
  btn.setAttribute = () => {};
  btn.removeAttribute = () => {};
  globalThis.setTimeout = () => 1; // never fires: the request came back first
  globalThis.clearTimeout = () => {};

  markBusy(btn)();

  assert.deepEqual(added, [], "nothing was shown for a request that was quick");
});

test("one tap firing several requests clears only when the last returns", () => {
  // Adding a drop-in also sets their gender. The control must not go
  // live again between the two.
  const { markBusy } = load();
  const btn = makeElement();
  btn.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
  btn.setAttribute = () => {};
  btn.removeAttribute = () => {};
  globalThis.setTimeout = () => 1;
  globalThis.clearTimeout = () => {};

  const first = markBusy(btn);
  const second = markBusy(btn);
  first();

  assert.equal(btn.disabled, true, "still waiting on the second");
  second();
  assert.equal(btn.disabled, false);
});

test("a page cached from before the scripts moved reloads itself once", () => {
  // The old HTML loads frontend/shared.js, now a forwarding stub.
  const { sourceOf, installGlobals } = require("./harness.js");
  installGlobals();
  const replaced = [];
  globalThis.location = { href: "https://x/member.html?as=a", replace: (u) => replaced.push(u) };
  const stub = new Function(sourceOf("shared.js"));

  stub();
  stub();

  assert.equal(replaced.length, 1);
  assert.match(replaced[0], /member\.html\?as=a&v=\d+$/);
});
