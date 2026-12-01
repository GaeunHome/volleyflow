const assert = require("node:assert/strict");
const test = require("node:test");
const { load } = require("./harness.js");

function signInAs(subject) {
  globalThis.liff = {
    init: async () => {},
    isLoggedIn: () => true,
    getIDToken: () => `token-${subject}`,
    getDecodedIDToken: () => ({ sub: subject }),
    getProfile: async () => ({ displayName: subject }),
  };
}

const ok = (data) => ({ ok: true, json: async () => data });
const denied = (status) => ({
  ok: false,
  status,
  statusText: "Access denied",
  json: async () => ({}),
});

test("test_account_switch_keeps_identity_and_response_cache_private", async () => {
  const { getJsonSWR, initLiffIdentity, authHeader } = load();
  const url = "http://api/clubs";
  globalThis.fetch = async (_url, options) =>
    options.method === "POST"
      ? ok({ id: JSON.parse(options.body).id_token })
      : ok([options.headers.Authorization]);
  localStorage.setItem(`vf_cache:${url}`, JSON.stringify(["unscoped"]));
  signInAs("Veylo");
  await initLiffIdentity("http://api", "test");
  await getJsonSWR(url, () => {}, { headers: authHeader() });
  signInAs("Nimvo");

  const identity = await initLiffIdentity("http://api", "test");
  const shown = [];
  await getJsonSWR(url, (data) => shown.push(data), { headers: authHeader() });

  assert.equal(identity.id, "token-Nimvo");
  assert.deepEqual(shown, [["Bearer token-Nimvo"]]);
  assert.equal(localStorage.getItem(`vf_cache:${url}`), null);
});

test("test_forbidden_write_rolls_back_and_shows_the_translated_reason", async () => {
  const page = load();
  signInAs("Veylo");
  globalThis.fetch = async () => ok({ id: 7 });
  await page.initLiffIdentity("http://api", "test");
  const url = "http://api/seasons/1";
  const roster = { guests: ["Nimvo"] };
  page.writeCache(url, roster);
  const view = page.makeElement();
  view.textContent = roster.guests.join();
  const messages = [];
  page.elements["vf-toasts"] = {
    appendChild: (toast) => messages.push(toast.textContent),
  };
  let state = roster;
  const run = page.optimisticRunner({
    getState: () => state,
    setState: (next) => {
      state = next;
    },
    repaint: () => {
      view.textContent = state.guests.join();
    },
  });
  const detail = "Only this club's organizer can do that";
  globalThis.fetch = async () => ({ ...denied(403), json: async () => ({ detail }) });

  const cancelled = await run(
    (draft) => {
      draft.guests = [];
    },
    () => page.postJson("http://api", "/drop-ins/8/cancel", {}),
    ""
  );

  assert.equal(cancelled, null);
  assert.equal(view.textContent, "Nimvo");
  assert.deepEqual(messages, ["只有管理員可以這麼做"]);
  assert.equal(document.body.classList.contains("vf-access-denied"), false);
  assert.deepEqual(page.readCache(url), { guests: ["Nimvo"] });
});

for (const status of [401, 403]) {
  test(`test_denied_protected_read_clears_cache_and_rejects_${status}`, async () => {
    const { accessDeniedMessage, getJsonSWR, initLiffIdentity, authHeader, readCache } = load();
    signInAs("Veylo");
    globalThis.fetch = async () => ok({ id: 7 });
    await initLiffIdentity("http://api", "test");
    const options = { headers: authHeader() };
    const url = "http://api/seasons/1";
    await getJsonSWR(url, () => {}, options);
    assert.deepEqual(readCache(url, options), { id: 7 });
    const notices = [];
    document.body.appendChild = (notice) => notices.push(notice);
    globalThis.fetch = async () => denied(status);

    const read = getJsonSWR(url, () => {}, options);

    await assert.rejects(read, { status });
    assert.equal(readCache(url, options), null);
    assert.deepEqual(Object.keys(localStorage), []);
    assert.equal(sessionStorage.getItem("vf_identity"), null);
    assert.equal(document.body.classList.contains("vf-access-denied"), true);
    assert.deepEqual(
      notices.map(({ id, textContent }) => [id, textContent]),
      [["vf-access-denied", accessDeniedMessage(status)]]
    );
  });
}

test("test_organizer_balances_wait_for_authorization_and_clear_on_revocation", async () => {
  delete globalThis.liff;
  const page = load("organizer-ledger.html");
  const api = page.apiBase();
  signInAs("Veylo");
  globalThis.fetch = async () => ok({ id: 7 });
  await page.initLiffIdentity(api, "test");
  const url = `${api}/clubs/${page.currentClubId()}/balances?season_id=1`;
  const rows = [{ player_id: 8, balance: "925" }];
  page.writeCache(url, rows, { headers: page.authHeader() });
  let reply;
  globalThis.fetch = () =>
    new Promise((resolve) => {
      reply = resolve;
    });
  const loading = page.loadBalances({ id: 1 });
  const paintedBeforeAuthorization = page.balanceOf(8).balance;
  reply(ok(rows));
  await loading;
  assert.equal(page.balanceOf(8).balance, "925");
  page.elements["ledger-tabs"].hidden = false;
  globalThis.fetch = async () => denied(403);

  assert.equal(paintedBeforeAuthorization, "0");
  await assert.rejects(page.loadBalances({ id: 1 }), { status: 403 });
  assert.equal(page.balanceOf(8).balance, "0");
  assert.equal(page.elements["ledger-tabs"].hidden, true);
});
