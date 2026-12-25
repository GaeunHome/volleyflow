// Talking to the API: who the user is, requests, and the response cache.

/** Whether the page is served from a development machine (localhost or a
 * private LAN address, so a phone on the same wifi works) rather than the
 * real site. Not a security boundary: it only means the real site never
 * offers a dev token. The real check is on the server
 * (auth.verify_id_token).
 */
function isLocalDev() {
  const h = location.hostname;
  if (["localhost", "127.0.0.1", "[::1]"].includes(h)) return true;
  // The three private IPv4 ranges (RFC 1918).
  return (
    /^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h) ||
    /^192\.168\.\d{1,3}\.\d{1,3}$/.test(h) ||
    /^172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}$/.test(h)
  );
}

/** Who to sign in as, from `?as=<name>`, for local work without LINE:
 *
 *     http://localhost:5500/member.html?as=小明
 *
 * Remembered for the session; `?as=` with no name clears it.
 */
function devIdentityName() {
  if (!isLocalDev()) return null;
  const asked = new URLSearchParams(location.search).get("as");
  try {
    if (asked !== null) {
      if (asked.trim()) sessionStorage.setItem("vf_dev_as", asked.trim());
      else sessionStorage.removeItem("vf_dev_as");
    }
    return sessionStorage.getItem("vf_dev_as");
  } catch (e) {
    return asked && asked.trim() ? asked.trim() : null;
  }
}

/** How long before a LINE ID token expires it is treated as spent, so a
 * request cannot arrive just after it lapsed.
 */
const LINE_TOKEN_MARGIN_SECONDS = 120;

/** Whether the LINE ID token this page would send is still valid. LINE ID
 * tokens last an hour and the SDK does not renew them, so a page left
 * open goes stale. True whenever there is nothing to check (local
 * sign-in, no LIFF, an undecodable token).
 */
function lineTokenIsFresh(nowMs) {
  if (devIdentityName()) return true;
  try {
    if (typeof liff === "undefined" || !liff.isLoggedIn()) return true;
    const decoded = liff.getDecodedIDToken();
    if (!decoded || typeof decoded.exp !== "number") return true;
    const now = (nowMs === undefined ? Date.now() : nowMs) / 1000;
    return decoded.exp - LINE_TOKEN_MARGIN_SECONDS > now;
  } catch (e) {
    return true;
  }
}

/** Drops the cached player row, so the next page asks the server who this
 * is.
 */
function forgetIdentity() {
  try {
    sessionStorage.removeItem("vf_identity");
  } catch (e) {
    // Storage blocked: nothing was cached.
  }
}

const _RESTART_KEY = "vf_line_restart_at";
const _RESTART_COOLDOWN_MS = 3 * 60 * 1000;

/** Starts the LINE session over to get a new ID token: LINE has no way to
 * renew one in place, but logging out and reloading signs in again.
 *
 * `signOut` is false when the token is fine but our record of the person
 * is gone; then only the cached identity is forgotten. At most once every
 * few minutes, so a server that keeps refusing does not cause a reload
 * loop. Returns whether it restarted.
 */
function restartLineSession(signOut = true) {
  let last = 0;
  try {
    last = Number(sessionStorage.getItem(_RESTART_KEY)) || 0;
  } catch (e) {
    // No storage: try each time rather than never.
  }
  if (Date.now() - last < _RESTART_COOLDOWN_MS) return false;
  try {
    sessionStorage.setItem(_RESTART_KEY, String(Date.now()));
  } catch (e) {
    // No storage: the reload is not counted.
  }
  forgetIdentity();
  toast("登入已過期，正在重新登入…");
  if (signOut) {
    try {
      if (typeof liff !== "undefined" && liff.isLoggedIn()) liff.logout();
    } catch (e) {
      // Reloading still helps if logout is unavailable.
    }
  }
  location.reload();
  return true;
}

/** Whether a refusal means the session has lapsed (and should be renewed)
 * rather than an answer to show.
 */
function identityLapsed(status, detail) {
  if (status === 401) {
    return /^(LINE rejected this ID token|Missing bearer token)$/.test(detail || "");
  }
  if (status === 404) return detail === "No player identified for this LINE account yet";
  return false;
}

let _watchingLineToken = false;

/** Checks the token when the page comes back into view, before anything is
 * tapped.
 */
function watchLineToken() {
  if (_watchingLineToken) return;
  _watchingLineToken = true;
  const check = () => {
    if (document.visibilityState === "hidden") return;
    if (!lineTokenIsFresh()) restartLineSession();
  };
  document.addEventListener("visibilitychange", check);
  if (typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("pageshow", check);
  }
}

/** The Authorization header for the current session, or {} without one.
 */
function authHeader() {
  const dev = devIdentityName();
  // Header values must be ASCII; auth.verify_id_token decodes the name.
  if (dev) return { Authorization: `Bearer dev:${encodeURIComponent(dev)}` };
  try {
    if (typeof liff !== "undefined" && liff.isLoggedIn()) {
      return { Authorization: `Bearer ${liff.getIDToken()}` };
    }
  } catch {
    console.warn("No LIFF identity available");
  }
  return {};
}

/** Starts LIFF (signing in by redirect if needed) and resolves the user
 * through POST /players/identify. Works in the LINE app and in a desktop
 * browser.
 *
 * Returns the player ({id, name, avatar_url, gender}), or a falsy value saying which side failed:
 *   null  - LINE's side (no LIFF, login declined, token rejected): open it in LINE.
 *   false - our server did not answer after three tries, almost always a sleeping free-tier instance: offer to reload.
 */
async function initLiffIdentity(apiBase, liffId) {
  _verifiedIdentity = null;
  clearLegacyResponseCache();
  // Skips LINE (see devIdentityName) but goes through the same identify
  // call, so everything after behaves as for a real user.
  const devName = devIdentityName();
  if (devName) {
    try {
      const token = `dev:${encodeURIComponent(devName)}`;
      const player = await postJson(apiBase, "/players/identify", {
        id_token: token,
        display_name: devName,
      });
      _verifiedIdentity = { scope: `dev:${devName}`, authorization: `Bearer ${token}` };
      return player;
    } catch {
      console.warn("Development login failed");
      return false;
    }
  }

  let profile;
  let subject;
  let token;
  try {
    await liff.init({ liffId });
    if (!liff.isLoggedIn()) {
      liff.login();
      return null; // page reloads after LINE login redirects back
    }
    // The session may hand back an expired token; see lineTokenIsFresh.
    if (!lineTokenIsFresh() && restartLineSession()) return null;
    watchLineToken();
    subject = liff.getDecodedIDToken?.()?.sub;
    token = liff.getIDToken();
    try {
      const cached = JSON.parse(sessionStorage.getItem("vf_identity"));
      if (token && subject && cached?.subject === subject && cached?.apiBase === apiBase) {
        _verifiedIdentity = { scope: `line:${subject}`, authorization: `Bearer ${token}` };
        return cached.player;
      }
      sessionStorage.removeItem("vf_identity");
    } catch (e) {
      // Identify when session storage is unavailable or the entry is invalid.
    }
    profile = await liff.getProfile();
  } catch {
    // LINE's side failed: retrying cannot help.
    console.warn("LIFF unavailable");
    return null;
  }

  // Our own server: the first request of the day may hit a sleeping free
  // instance (about 30 seconds, sometimes a 502), so retry, and report a
  // server failure rather than a login failure.
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const identified = await postJson(apiBase, "/players/identify", {
        id_token: token,
        display_name: profile.displayName,
        picture_url: profile.pictureUrl,
      });
      if (subject && authHeader().Authorization === `Bearer ${token}`) {
        _verifiedIdentity = { scope: `line:${subject}`, authorization: `Bearer ${token}` };
        try {
          sessionStorage.setItem(
            "vf_identity",
            JSON.stringify({ subject, apiBase, player: identified })
          );
        } catch (e) {
          // Private mode: identify again on the next page.
        }
      }
      return identified;
    } catch (e) {
      // A rejected token is an answer, not a cold start.
      if (e.status === 401 || e.status === 403) {
        console.warn("Identity rejected");
        return null;
      }
      console.warn(`Identity lookup failed (attempt ${attempt + 1})`);
      if (attempt < 2) await new Promise((r) => setTimeout(r, 1500 * (attempt + 1)));
    }
  }
  return false;
}

/** POSTs or PUTs a JSON body with the caller's token and returns the
 * parsed response, or throws with the API's error detail translated.
 */
async function postJson(apiBase, path, body, method) {
  // Never send a token known to be expired: restart the session instead.
  if (!lineTokenIsFresh() && restartLineSession()) {
    const error = new Error("登入已過期，正在重新登入…");
    error.status = 401;
    throw error;
  }
  // The pressed control shows the wait and stops taking taps (see
  // markBusy); the page marker covers optimistic actions whose button is
  // already gone (see beginPendingWrite).
  const done = markBusy(_pressed);
  // Identifying writes nothing, so it shows no saving marker.
  const settled = identifiesOnly(path) ? () => {} : beginPendingWrite();
  let res;
  let data;
  try {
    res = await apiFetch(`${apiBase}${path}`, {
      method: method || "POST",
      headers: { "Content-Type": "application/json", ...authHeader() },
      body: JSON.stringify(body),
    });
    data = await res.json().catch(() => ({}));
  } finally {
    done();
    settled();
  }
  if (!res.ok) {
    const raw = data.detail || res.statusText;
    if (identityLapsed(res.status, raw)) restartLineSession(res.status === 401);
    const error = new Error(apiFailureMessage(res.status, data.detail));
    // Lets callers tell "no answer" from "answered no".
    error.status = res.status;
    // The untranslated detail, for callers that check for a specific
    // condition.
    error.rawMessage = raw;
    throw error;
  }
  // Any write invalidates every cached read; dropping them all is cheap
  // and cannot get invalidation wrong. Except identify, which writes
  // nothing and runs first on every page load.
  if (!identifiesOnly(path)) {
    clearResponseCache({ keepPeople: keepsPeople(path) });
  }
  return data;
}

/** Whether a write leaves the in-memory roster and guest lists valid: the
 * most common actions (an absence, undoing one, leaving the queue)
 * introduce, rename or remove nobody. Anything not obviously safe stays
 * off the list.
 */
function keepsPeople(path) {
  return (
    /^\/absences$/.test(path) ||
    /^\/absences\/\d+\/cancel$/.test(path) ||
    /^\/waitlist\/\d+\/cancel$/.test(path)
  );
}

/** Identifying the caller, which changes nothing any cached read returns.
 */
function identifiesOnly(path) {
  return /^\/players\/identify$/.test(path);
}

const LEGACY_CACHE_PREFIX = "vf_cache:";
const CACHE_PREFIX = "vf_response:";
let _verifiedIdentity = null;
let _accessRefusal = 0;
const _accessDeniedHandlers = [];

function clearLegacyResponseCache() {
  removeStoredResponses(LEGACY_CACHE_PREFIX);
}

function removeStoredResponses(prefix) {
  try {
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith(prefix)) localStorage.removeItem(key);
    }
  } catch (e) {
    // Storage may be unavailable.
  }
}

function cacheKey(url, options) {
  const authorization = options?.headers?.Authorization;
  if (
    _accessRefusal ||
    !authorization ||
    authorization !== _verifiedIdentity?.authorization ||
    authorization !== authHeader().Authorization ||
    !lineTokenIsFresh()
  ) {
    return null;
  }
  return `${CACHE_PREFIX}${encodeURIComponent(_verifiedIdentity.scope)}:${url}`;
}

function readCache(url, options = { headers: authHeader() }) {
  const key = cacheKey(url, options);
  if (key === null) return null;
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? null : JSON.parse(raw);
  } catch (e) {
    return null;
  }
}

function writeCache(url, data, options = { headers: authHeader() }) {
  const key = cacheKey(url, options);
  if (key === null) return;
  try {
    localStorage.setItem(key, JSON.stringify(data));
  } catch (e) {
    // Quota or private mode: caching is optional.
  }
}

function onAccessDenied(handler) {
  _accessDeniedHandlers.push(handler);
}

function accessError(status) {
  const error = new Error(accessDeniedMessage(status));
  error.status = status;
  return error;
}

function requireCurrentAccess(options) {
  if (_accessRefusal) throw accessError(_accessRefusal);
  const authorization = options?.headers?.Authorization;
  if (authorization && authorization !== authHeader().Authorization) throw accessError(401);
}

function clearProtectedView(status) {
  _accessRefusal = status;
  _verifiedIdentity = null;
  clearResponseCache();
  forgetIdentity();
  const notice = document.createElement("section");
  notice.id = "vf-access-denied";
  notice.setAttribute("role", "alert");
  notice.textContent = accessDeniedMessage(status);
  const retry = document.createElement("button");
  retry.type = "button";
  retry.textContent = accessDeniedRetryLabel;
  retry.addEventListener("click", () => location.reload());
  notice.appendChild(retry);
  document.body.appendChild(notice);
  document.body.classList.add("vf-access-denied");
  for (const handler of _accessDeniedHandlers) handler();
}

async function apiFetch(url, options) {
  requireCurrentAccess(options);
  let response;
  try {
    response = await fetch(url, { ...options, cache: "no-store" });
  } catch (cause) {
    throw new Error(networkFailedMessage, { cause });
  }
  requireCurrentAccess(options);
  const method = options?.method ?? "GET";
  if (method.toUpperCase() === "GET" && (response.status === 401 || response.status === 403)) {
    clearProtectedView(response.status);
  }
  return response;
}

/** Stale-while-revalidate GET: calls `onData(data, { fresh })` with this
 * device's cached copy at once (`fresh: false`), then with the network's
 * copy if it differs (`fresh: true`). Every page load chains several
 * sequential requests, so painting from the cache first hides the wait.
 * Renderers rebuild their container, so being called twice is safe.
 *
 * Anything irreversible must wait for `fresh`: a cached copy is a guess.
 * If the network fails after a cached copy was shown, the failure is
 * swallowed; with no cache, it throws.
 */
async function getJsonSWR(url, onData, options = { headers: authHeader() }, { freshOnly } = {}) {
  requireCurrentAccess(options);
  const cached = freshOnly ? null : readCache(url, options);
  const hadCache = cached !== null;
  if (hadCache) onData(cached, { fresh: false });

  try {
    const res = await apiFetch(url, options);
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      // A lapsed identity restarts the session instead of hiding behind
      // the cache.
      if (identityLapsed(res.status, data.detail)) restartLineSession(res.status === 401);
      if (res.status === 401 || res.status === 403) throw accessError(res.status);
      throw new Error(apiFailureMessage(res.status, data.detail));
    }
    const fresh = await res.json();
    requireCurrentAccess(options);
    const changed = JSON.stringify(fresh) !== JSON.stringify(cached);
    writeCache(url, fresh, options);
    if (!hadCache || changed) onData(fresh, { fresh: true });
    return fresh;
  } catch (e) {
    requireCurrentAccess(options);
    if (hadCache) {
      console.warn("Revalidation failed, keeping cached copy");
      return cached;
    }
    throw e;
  }
}

/** This club's people, kept for the life of the page. Declared before
 * clearResponseCache, which clears it.
 */
const _clubMemberCache = {};
const _myGuestCache = {};

/** People this viewer has brought to this club before, offered as a tap so
 * the same friend is not typed in as a new person each week. Returns []
 * on failure; the text field still works.
 */
async function fetchMyGuests(apiBase, clubId) {
  const url = `${apiBase}/clubs/${clubId}/my-guests`;
  const options = { headers: authHeader() };
  const key = cacheKey(url, options);
  if (key !== null && Object.prototype.hasOwnProperty.call(_myGuestCache, key)) {
    return _myGuestCache[key];
  }
  try {
    const res = await apiFetch(url, options);
    const guests = res.ok ? await res.json() : [];
    requireCurrentAccess(options);
    if (res.ok && key !== null) _myGuestCache[key] = guests;
    return guests;
  } catch {
    console.warn("Could not load previous guests");
    return [];
  }
}

/** Drops every cached response; called after every write. */
function clearResponseCache(options) {
  // The in-memory roster and guest list go too, unless the write
  // introduced nobody (see keepsPeople).
  if (!(options && options.keepPeople)) {
    for (const key of Object.keys(_clubMemberCache)) delete _clubMemberCache[key];
    for (const key of Object.keys(_myGuestCache)) delete _myGuestCache[key];
  }
  removeStoredResponses(CACHE_PREFIX);
  clearLegacyResponseCache();
}

/** DELETE with the caller's token; the mirror of postJson, including
 * clearing the cache.
 */
async function deleteJson(apiBase, path) {
  // As in postJson: never send an expired token.
  if (!lineTokenIsFresh() && restartLineSession()) {
    const error = new Error("登入已過期，正在重新登入…");
    error.status = 401;
    throw error;
  }
  const done = markBusy(_pressed);
  const settled = beginPendingWrite();
  let res;
  try {
    res = await apiFetch(`${apiBase}${path}`, {
      method: "DELETE",
      headers: authHeader(),
    });
  } finally {
    done();
    settled();
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const raw = data.detail || res.statusText;
    if (identityLapsed(res.status, raw)) restartLineSession(res.status === 401);
    const error = new Error(apiFailureMessage(res.status, data.detail));
    error.status = res.status;
    error.rawMessage = raw;
    throw error;
  }
  clearResponseCache();
}

/** Everyone in a club, for the 指定代打 picker before falling back to typing a
 * name. Members only. Returns [] on failure, leaving the text field.
 */
async function fetchClubMembers(apiBase, clubId) {
  // Kept for the life of the page instead of refetched on every reload;
  // clearResponseCache drops it after writes that change people.
  const url = `${apiBase}/clubs/${clubId}/members`;
  const options = { headers: authHeader() };
  const key = cacheKey(url, options);
  if (key !== null && Object.prototype.hasOwnProperty.call(_clubMemberCache, key)) {
    return _clubMemberCache[key];
  }
  try {
    const res = await apiFetch(url, options);
    const members = res.ok ? await res.json() : [];
    requireCurrentAccess(options);
    if (res.ok && key !== null) _clubMemberCache[key] = members;
    return members;
  } catch {
    console.warn("Could not load club members");
    return [];
  }
}

/** Lets a loader discard its result when a newer run has started.
 * getJsonSWR answers twice, so two loads are often in flight and may
 * finish out of order; the older must not paint over the newer.
 *
 * Take a ticket at the top of the loader and check it after every await,
 * before touching the DOM or shared state.
 */
function staleGuard() {
  let latest = 0;
  return {
    take: () => ++latest,
    current: (ticket) => ticket === latest,
  };
}

/** How many times this page has changed its own copy of the data without
 * waiting for the server.
 *
 * A read that left before the latest local change describes the roster as
 * it was and must be dropped rather than painted, or a tap appears to
 * undo itself until the next refresh. staleGuard orders responses against
 * each other; this orders them against what the person has already done.
 */
let _localRevision = 0;

function bumpLocalRevision() {
  _localRevision += 1;
  return _localRevision;
}

function localRevision() {
  return _localRevision;
}

/** The build these scripts belong to. The deploy writes its commit here, as
 * it does into every page; empty as checked in, which turns the check off.
 */
const SCRIPT_BUILD = "";

/** Reloads the page once when its HTML is older than its scripts.
 *
 * LINE's browser caches HTML for a long time, and a cached page asks for
 * its scripts by the `?v=` stamps it was deployed with. GitHub Pages
 * ignores the query string and answers with the current files, so cached
 * HTML with fresh scripts is normal and would hide markup changes. Only
 * the scripts can tell: the stamps on their URLs come from the same HTML
 * as its <meta>, and always agree with it. On a mismatch between the
 * page's <meta> and the build written into this file, the page reloads
 * with a cache-busting parameter, once (`vf_reloaded` prevents a loop).
 */
function assertFreshBuild(wanted = SCRIPT_BUILD) {
  const meta = document.querySelector('meta[name="vf-build"]');
  if (!meta || !wanted) return; // local file, or before the deploy stamps it
  const have = (meta.getAttribute("content") || "").trim();
  if (!have || wanted === have) return;

  try {
    if (sessionStorage.getItem("vf_reloaded") === wanted) return;
    sessionStorage.setItem("vf_reloaded", wanted);
  } catch (e) {
    return; // private mode: better a stale page than a reload loop
  }
  const url = new URL(location.href);
  url.searchParams.set("v", wanted);
  location.replace(url.toString());
}

assertFreshBuild();

/** Which API this page talks to: production on the real site, otherwise
 * port 8000 on whatever host served the page (on a phone, localhost would
 * be the phone).
 */
function apiBase() {
  if (!isLocalDev()) return "https://volleyflow.onrender.com";
  return `http://${location.hostname}:8000`;
}
