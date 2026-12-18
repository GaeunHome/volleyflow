const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { makeElement, sourceOf } = require("../frontend/harness.js");

const forkSource = (name) =>
  readFileSync(path.join(process.env.VOLLEYFLOW_FORK_FRONTEND, name), "utf8");
const blockedStorage = new Proxy({}, {
  get() { throw new Error("session storage blocked"); },
});

async function profileBoot(source) {
  let signIns = 0;
  const globals = {
    apiBase: () => "https://api.example",
    sessionStorage: blockedStorage,
    showPageLoading() {},
    document: { getElementById: makeElement },
    async initLiffIdentity() { signIns++; return null; },
    signInFailureHtml: () => "",
  };
  const code = source("js/pages/profile.js").replace(
    "(async function init()", "globalThis.boot = (async function init()",
  );
  try {
    vm.runInNewContext(code, globals);
    await globals.boot;
    return { signIns };
  } catch (error) {
    return { signIns, error: error.message };
  }
}

function clubLookup(source) {
  try {
    return { clubId: vm.runInNewContext(
      source("js/common/clubs.js") + "\ncurrentClubId();",
      { sessionStorage: blockedStorage },
    ) };
  } catch (error) {
    return { error: error.message };
  }
}

function expiredTokenReloads(source) {
  let reloads = 0;
  const code = source("js/common/api.js") + "\nif (!lineTokenIsFresh()) restartLineSession();";
  const globals = {
    sessionStorage: blockedStorage,
    toast() {},
    document: { querySelector: () => null },
    location: { hostname: "club.example", reload() { reloads++; } },
    liff: { isLoggedIn: () => true, getDecodedIDToken: () => ({ exp: 1 }), logout() {} },
  };
  vm.runInNewContext(code, { ...globals });
  vm.runInNewContext(code, { ...globals });
  return reloads;
}

test("test_fork_profile_with_blocked_storage_preserves_boot_behavior", async () => {
  assert.deepEqual(await profileBoot(forkSource), await profileBoot(sourceOf));
});

test("test_fork_club_lookup_with_blocked_storage_preserves_lookup_behavior", () => {
  assert.deepEqual(clubLookup(forkSource), clubLookup(sourceOf));
});

test("test_fork_expired_token_with_blocked_storage_preserves_reload_behavior", () => {
  assert.equal(expiredTokenReloads(forkSource), expiredTokenReloads(sourceOf));
});
