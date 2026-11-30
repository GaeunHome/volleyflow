// A member's week, walked the way a member walks it: see the next game,
// take the night off, arrange somebody to stand in, change your mind,
// then look at what you owe.
//
// Every step is a different screen and they hand state to each other, so
// this is the one check that would notice the hero card and the game
// sheet disagreeing about whether you are playing.
//
// Builds its own club so the seeded one stays as the other checks left
// it, and deletes it afterwards.

const { chromium } = require("playwright");

const BASE = "http://localhost:5500";
const API = "http://localhost:8000";
const ORGANIZER = "周恆";
const MEMBER = "週測甲";
const SUB = "週測代打";
// A plain 臨打 — signed up through the sheet, nobody's arranged
// substitute. The FIFO match is what makes their fee refund the absence.
const GUEST = "週測臨打";

const asOrganizer = {
  Authorization: `Bearer dev:${encodeURIComponent(ORGANIZER)}`,
  "Content-Type": "application/json",
};

let failed = 0;
function report(name, problems) {
  console.log(`${problems.length ? "FAIL" : "ok  "} ${name}`);
  for (const p of problems) console.log(`       ${p}`);
  if (problems.length) failed += 1;
}

const post = async (path, body, headers) =>
  (
    await fetch(`${API}${path}`, {
      method: "POST",
      headers: headers || asOrganizer,
      body: JSON.stringify(body || {}),
    })
  ).json();
const get = async (path) => (await fetch(`${API}${path}`, { headers: asOrganizer })).json();

/** A date this many days out, written the way the app writes one. Local
 * parts, never toISOString(): Taiwan is UTC+8, so going through UTC
 * moves the day. */
function inDays(days) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

(async () => {
  // The member needs a LINE identity before the season names them, or
  // the roster creates a second person with the same name.
  const member = await (
    await fetch(`${API}/players/identify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id_token: `dev:${encodeURIComponent(MEMBER)}`, display_name: MEMBER }),
    })
  ).json();

  const club = await post("/clubs", { name: "一週測試" });
  const invite = await get(`/clubs/${club.id}/invite`);
  await post(
    `/clubs/${club.id}/join`,
    { invite: invite.token, wants_fixed_membership: true },
    {
      Authorization: `Bearer dev:${encodeURIComponent(MEMBER)}`,
      "Content-Type": "application/json",
    }
  );
  await post(`/clubs/${club.id}/members/${member.id}/approve`, { as_fixed: true });

  const season = await post(`/clubs/${club.id}/seasons`, {
    total_venue_cost: "1200",
    game_dates: [inDays(7), inDays(14)],
    member_names: [ORGANIZER, MEMBER],
    capacity: 4,
    minimum_roster: 1,
  });
  const game = season.games[0];

  const errors = [];
  const browser = await chromium.launch({ channel: "msedge" });
  const page = await browser.newPage({ viewport: { width: 390, height: 900 } });
  page.on("pageerror", (e) => errors.push(`JS: ${String(e).slice(0, 140)}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`console: ${m.text().slice(0, 140)}`);
  });
  page.on("dialog", (d) => d.accept());
  await page.addInitScript((id) => localStorage.setItem("vf_club", String(id)), club.id);

  try {
    await page.goto(`${BASE}/member.html?as=${encodeURIComponent(MEMBER)}`);
    await page.waitForFunction(() => typeof currentSeason !== "undefined" && currentSeason, null, {
      timeout: 20000,
    });
    await page.waitForTimeout(600);

    const opening = await page.evaluate(() => ({
      hero: document
        .querySelector("#hero-wrap")
        .innerText.replace(/\s+/g, " ")
        .trim()
        .slice(0, 120),
      canTakeLeave: !!document.querySelector('#hero-wrap button[onclick^="recordAbsence"]'),
    }));
    report("打開就看到下一場，而且可以請假", [
      ...(opening.canTakeLeave ? [] : ["首頁上沒有請假的按鈕"]),
      ...(opening.hero.includes("/") ? [] : [`資訊卡上看不到日期: ${opening.hero}`]),
    ]);

    // 請假
    await page.click('#hero-wrap button[onclick^="recordAbsence"]');
    await page.waitForTimeout(1800);
    const afterLeave = await page.evaluate(() => ({
      canCancel: !!document.querySelector('#hero-wrap button[onclick^="cancelAbsence"]'),
    }));
    const serverAfterLeave = await get(`/seasons/${season.id}`);
    const awayNames = serverAfterLeave.games[0].absences.map((a) => a.player_name);
    report("請假之後，畫面和伺服器都說你不來了", [
      ...(afterLeave.canCancel ? [] : ["按鈕沒有換成取消請假"]),
      ...(awayNames.includes(MEMBER)
        ? []
        : [`伺服器上的請假名單是 ${awayNames.join("、") || "空的"}`]),
    ]);

    // 請假了，但還沒有人遞補，所以還是不退費. The only step where an absence exists and
    // nothing fills it, which is what guards the rule that an absence is
    // refunded only if somebody fills the slot.
    await page.waitForSelector("#balance-chip:not([hidden])", { timeout: 20000 });
    await page.click("#balance-chip");
    await page.waitForSelector("#ledger-backdrop:not([hidden])", { timeout: 15000 });
    await page.waitForTimeout(1000);
    const noCover = await page.evaluate(
      () => (document.getElementById("lg-estimate") || {}).innerText || ""
    );
    report("請假但沒人遞補時，預估退費是 $0", [
      ...(noCover.includes("$0")
        ? []
        : [`沒人遞補就不該退，畫面寫的是「${noCover.replace(/\s+/g, " ")}」`]),
    ]);
    await page.click("#ledger-backdrop .gsheet-close");
    await page.waitForSelector("#ledger-backdrop", { state: "hidden", timeout: 10000 });

    // 指定代打, from the game sheet. Never swallow the click that opens
    // it: a missed open leaves every later click hammering a hidden
    // element for thirty seconds and blames the wrong thing.
    await page.click("#hero-wrap .hero-more");
    await page.waitForSelector("#game-sheet-backdrop:not([hidden])", { timeout: 10000 });
    // The sheet has three tabs and 指定代打 lives in 請假; the other
    // panels are hidden, so the button exists long before it is visible.
    await page.click('#game-sheet-backdrop button[data-gd-tab="absent"]');
    await page.waitForSelector('#game-sheet-backdrop [data-gd-panel="absent"]:not([hidden])', {
      timeout: 10000,
    });
    const absenceId = serverAfterLeave.games[0].absences.find((a) => a.player_name === MEMBER).id;
    // Expand this absence row to reveal its actions.
    const assign = page.locator(`[data-toggle-sub="${absenceId}"]`);
    const absenceRow = page
      .locator('#game-sheet-backdrop [data-gd-panel="absent"] .att-row')
      .filter({ has: assign });
    await absenceRow.locator("[data-row-toggle]").click();
    await absenceRow.locator('[data-row-toggle][aria-expanded="true"]').waitFor();
    await assign.click();
    await page.waitForSelector(`[data-sub-name="${absenceId}"]`, { timeout: 10000 });
    await page.fill(`[data-sub-name="${absenceId}"]`, SUB);
    await page.click(`[data-confirm-sub="${absenceId}"]`);
    await page.waitForTimeout(2000);
    const withSub = await get(`/seasons/${season.id}`);
    const covered = withSub.games[0].absences.find((a) => a.id === absenceId);
    report("指定代打之後，那一場有人替你上場", [
      ...(covered && covered.filled_by ? [] : ["伺服器上沒有記到代打"]),
      ...(covered && covered.filled_by === SUB ? [] : [`記到的是 ${covered && covered.filled_by}`]),
    ]);

    // 取消請假 — the stand-in is released with it.
    // Shut it the way a person would, so the close button stays checked.
    await page.click("#game-sheet-backdrop .gsheet-close");
    // state: "hidden" — waitForSelector defaults to waiting for a
    // *visible* element, so asking it for `[hidden]` waits for something
    // that can never happen and blames the sheet for not closing.
    await page.waitForSelector("#game-sheet-backdrop", { state: "hidden", timeout: 10000 });
    // With somebody standing in, the card stops offering 取消請假 and
    // offers 取消代打 instead: you take the arrangement back first, then
    // the leave. Two taps rather than one that would quietly drop
    // another person's evening. This is the state a member actually
    // sees, so it is checked rather than clicked past.
    const covering = await page.evaluate(() => ({
      text: document
        .getElementById("hero-wrap")
        .innerText.replace(/\s+/g, " ")
        .trim()
        .slice(0, 160),
      cancelsSub: !!document.querySelector('#hero-wrap button[onclick^="cancelDropIn"]'),
    }));
    report("安排好代打之後，資訊卡說得出是誰替你上場", [
      ...(covering.text.includes(SUB) ? [] : [`資訊卡寫的是: ${covering.text}`]),
      ...(covering.cancelsSub ? [] : ["沒有取消代打的按鈕"]),
    ]);

    // 預估退費 — checked here, with exactly one absence and somebody
    // standing in it, because this is the only moment in the walk where
    // the right answer is a known number rather than "more than zero".
    //
    // The figure must equal that one game's share and nothing else. An
    // assertion of `> 0` would pass the likeliest way to get this wrong:
    // counting every absence instead of only the ones with filled_by
    // set. Season here is 1200 over two games at capacity 4, so a share
    // is 150 — read from the server rather than written down, so a
    // change to the pricing rules moves the expectation with it.
    //
    // The second half matters more than the first: the estimate is not
    // on the ledger, so the headline must not move when it appears.
    // summaryRows reconciles its lines against ledger.balance and adds
    // an 其他 row for any difference — an estimate counted into the
    // total would invent a phantom 其他 worth exactly the estimate, and
    // the sheet would be lying about money.
    await page.waitForSelector("#balance-chip:not([hidden])", { timeout: 20000 });
    await page.click("#balance-chip");
    await page.waitForSelector("#ledger-backdrop:not([hidden])", { timeout: 15000 });
    await page.waitForTimeout(1200);
    const withRefund = await page.evaluate(() => ({
      estimate: (document.getElementById("lg-estimate") || {}).innerText || "",
      total: (document.getElementById("lg-total") || {}).innerText || "",
    }));
    const ledgerNow = await get(`/clubs/${club.id}/players/${member.id}/ledger`);
    // withSub, not `season`: POST /clubs/{id}/seasons answers with
    // SeasonOut, whose games are GameOut — id, date and status only.
    // `share` lives on GameDetailOut, which is what GET /seasons/{id}
    // returns, and withSub is already one of those.
    const share = String(Math.abs(Number(withSub.games[0].share)));
    report("有人補上的請假，帳務面板說得出預估退費", [
      ...(withRefund.estimate ? [] : ["面板上沒有預估退費那一塊"]),
      ...(withRefund.estimate.includes(`$${share}`)
        ? []
        : [`預估應該是 $${share}，畫面寫的是「${withRefund.estimate.replace(/\s+/g, " ")}」`]),
      ...(withRefund.total.includes(`$${Math.abs(Number(ledgerNow.balance))}`)
        ? []
        : [`總額被預估動到了: ${withRefund.total.replace(/\s+/g, " ")}`]),
    ]);
    await page.click("#ledger-backdrop .gsheet-close");
    await page.waitForSelector("#ledger-backdrop", { state: "hidden", timeout: 10000 });

    // 取消代打, then 取消請假 — the way back is the way in, reversed.
    await page.click('#hero-wrap button[onclick^="cancelDropIn"]');
    await page.waitForSelector('#hero-wrap button[onclick^="cancelAbsence"]', { timeout: 15000 });
    await page.click('#hero-wrap button[onclick^="cancelAbsence"]');
    await page.waitForTimeout(2200);
    const back = await get(`/seasons/${season.id}`);
    const stillAway = back.games[0].absences.map((a) => a.player_name);
    const playing = back.games[0].confirmed_drop_ins.map((d) => d.player_name);
    report("收回代打再取消請假，名單回到原狀", [
      ...(stillAway.includes(MEMBER) ? ["伺服器上還記著請假"] : []),
      ...(playing.includes(SUB) ? [`${SUB} 還留在名單上`] : []),
    ]);

    // 看自己的帳
    await page.click("#balance-chip");
    await page.waitForTimeout(1200);
    const ledger = await page.evaluate(() => ({
      open: !document.getElementById("ledger-backdrop").hidden,
      total: (document.getElementById("lg-total") || {}).innerText || "",
      entries: document.querySelectorAll(
        "#lg-entries .set-row, #lg-entries .m-row, #lg-entries > div"
      ).length,
      // The zero case: the stand-in was cancelled and the leave
      // withdrawn, so nothing is refundable and the block says $0 and
      // why.
      estimate: (document.getElementById("lg-estimate") || {}).innerText || "",
      estimateShown: !(document.getElementById("lg-estimate") || {}).hidden,
      // A panel opened before myLedger arrives must repaint when it
      // does. Counting rows cannot see a stuck spinner (it is one div
      // too), so the panel's text is read instead.
      body: (document.getElementById("lg-entries") || {}).innerText || "",
    }));
    report("自己的帳看得到季費", [
      ...(ledger.open ? [] : ["帳務面板沒有打開"]),
      ...(ledger.total.includes("$") ? [] : [`總額看不到金額: ${ledger.total}`]),
      ...(ledger.entries > 0 ? [] : ["一筆紀錄都沒有"]),
      ...(ledger.body.includes("載入中") ? ["面板卡在「載入中」"] : []),
      // 沒有可退時仍要說話，而且要說 $0 —— 不是藏起來。
      ...(ledger.estimateShown ? [] : ["沒有可退時，預估那一塊整個不見了"]),
      ...(ledger.estimate.includes("$0")
        ? []
        : [`沒有人遞補，預估應該是 $0，畫面寫的是「${ledger.estimate.replace(/\s+/g, " ")}」`]),
      ...errors,
    ]);

    // 報名臨打之後，預估退費要立刻變，不必重整. The signup's optimistic path cannot know
    // which absence the server's FIFO matched, so it must re-read when
    // there is an unfilled absence. Last in the walk, so the extra
    // drop-in does not change the premise of earlier steps. Driven
    // through the screen, since posting to the API skips the optimistic
    // path.
    await page.click("#ledger-backdrop .gsheet-close");
    await page.waitForSelector("#ledger-backdrop", { state: "hidden", timeout: 10000 });
    await page.click('#hero-wrap button[onclick^="recordAbsence"]');
    await page.waitForTimeout(1800);

    // By onclick, not by .hact: on leave the card carries three of them
    // — 指定代打, 取消請假 and this one — so .hact would open the
    // substitute picker instead, and the wait below would blame the
    // signup sheet for never appearing. Same convention the rest of this
    // file already uses for recordAbsence and cancelDropIn.
    await page.click('#hero-wrap button[onclick^="openSignup"]');
    await page.waitForSelector("#signup-backdrop:not([hidden])", { timeout: 10000 });
    await page.click("#su-add");
    await page.waitForSelector("[data-person-picker]:not([hidden])", { timeout: 10000 });
    await page.fill("[data-person-name-input]", GUEST);
    await page.selectOption("[data-person-gender-input]", "male");
    await page.click("[data-person-confirm]");
    await page.waitForSelector("[data-person-picker]", { state: "hidden", timeout: 10000 });
    await page.click("#su-go");
    await page.waitForTimeout(2500);

    // No reload between the signup and this read — that is the point.
    await page.waitForSelector("#balance-chip:not([hidden])", { timeout: 20000 });
    await page.click("#balance-chip");
    await page.waitForSelector("#ledger-backdrop:not([hidden])", { timeout: 15000 });
    await page.waitForTimeout(1200);
    const afterSignup = await page.evaluate(
      () => (document.getElementById("lg-estimate") || {}).innerText || ""
    );
    report("報名臨打之後，預估退費不必重整就會變", [
      ...(afterSignup.includes(`$${share}`)
        ? []
        : [`有人補上了，預估應該是 $${share}，畫面寫的是「${afterSignup.replace(/\s+/g, " ")}」`]),
    ]);

    // 幫別人報的臨打，名單上要看得出是誰報的. GUEST was signed up by MEMBER, so the row
    // names MEMBER; a signup made for oneself carries no note. The note
    // replaces 臨打, and 代 X still wins over it.
    await page.click("#ledger-backdrop .gsheet-close");
    await page.waitForSelector("#ledger-backdrop", { state: "hidden", timeout: 10000 });
    await page.click("#hero-wrap .hero-more");
    await page.waitForSelector("#game-sheet-backdrop:not([hidden])", { timeout: 10000 });
    await page.click('#game-sheet-backdrop button[data-gd-tab="attending"]');
    await page.waitForSelector('#game-sheet-backdrop [data-gd-panel="attending"]:not([hidden])', {
      timeout: 10000,
    });
    // The drawn row *and* the object it was drawn from. A red here is
    // either "the server never sent brought_by_name" or "it arrived and
    // the row ignored it", and those have different fixes — hard to tell
    // apart because the signup path draws a frontend-built object rather
    // than the server's row.
    const guestRow = await page.evaluate((guest) => {
      const rows = [...document.querySelectorAll('[data-gd-panel="attending"] .att-row')];
      const row = rows.find((r) => r.innerText.includes(guest));
      const season = typeof currentSeason !== "undefined" ? currentSeason : null;
      let held = null;
      for (const g of (season || {}).games || []) {
        const d = (g.confirmed_drop_ins || []).find((x) => x.player_name === guest);
        if (d) held = d;
      }
      return {
        text: row ? row.innerText.replace(/\s+/g, " ").trim() : "",
        held: held ? JSON.stringify(held) : "（currentSeason 裡沒有這個人）",
      };
    }, GUEST);
    // The third source, and the only authoritative one. js/common/ caches
    // every GET in localStorage under vf_cache: and draws the cached copy
    // before the network answers (getJsonSWR), so currentSeason can be a
    // stale copy rather than what the API just said. Asking the API
    // directly is what separates the three explanations — the server
    // never sent the field, the server sent it and the cache overruled
    // it, or both were right and the row ignored it.
    const fresh = await get(`/seasons/${season.id}`);
    let served = "（伺服器的名單裡沒有這個人）";
    for (const g of fresh.games || []) {
      const d = (g.confirmed_drop_ins || []).find((x) => x.player_name === GUEST);
      if (d) served = JSON.stringify(d);
    }
    report("幫別人報的臨打，名單上說得出是誰報的", [
      ...(guestRow.text ? [] : [`名單上找不到 ${GUEST}`]),
      ...(guestRow.text.includes(MEMBER)
        ? []
        : [
            `應該註明是 ${MEMBER} 報的，那一列寫的是「${guestRow.text}」`,
            `前端手上的那筆：${guestRow.held}`,
            `伺服器現在的那一筆：${served}`,
          ]),
    ]);
  } finally {
    await browser.close();
    await fetch(`${API}/clubs/${club.id}`, { method: "DELETE", headers: asOrganizer });
  }

  console.log(failed ? `\n${failed} 項有問題。` : "\n成員的一週走起來都正常。");
  process.exit(failed ? 1 : 0);
})();
