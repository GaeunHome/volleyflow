// Choosing a club before being shown one.
//
// The rule has two halves and they fail in opposite directions, neither
// of which raises an error:
//
//   - more than one club  -> ask first, or somebody with three clubs is
//                            dropped into whichever they looked at last
//   - exactly one club,
//     or ?club= given     -> do not ask, or every open costs a tap whose
//                            answer was never in doubt
//
// The ?club= half is not hypothetical. The money page's 前往這個球隊
// button writes the club and navigates here; without the parameter the
// picker would open and ask which club to look at, immediately after the
// reader picked one.
//
// Needs two clubs on the dev database. seed_dev.py builds one, so a
// second was created by hand (週三晚場（多隊測試）) and is deliberately
// left in place — without it this check cannot run at all.

const { chromium } = require("playwright");

const BASE = "http://localhost:5500";
const API = "http://localhost:8000";
const WHO = "周恆";

const auth = {
  Authorization: `Bearer dev:${encodeURIComponent(WHO)}`,
  "Content-Type": "application/json",
};

let failed = 0;
function report(name, problems) {
  console.log(`${problems.length ? "FAIL" : "ok  "} ${name}`);
  for (const p of problems) console.log(`       ${p}`);
  if (problems.length) failed += 1;
}

(async () => {
  const clubs = await (await fetch(`${API}/clubs`, { headers: auth })).json();
  if (!Array.isArray(clubs) || clubs.length < 2) {
    console.log(`FAIL 這個檢查需要兩個以上的球隊，目前只有 ${clubs.length || 0} 個。`);
    process.exit(1);
  }

  const browser = await chromium.launch({ channel: "msedge" });
  const errors = [];
  try {
    // --- more than one club: ask ---
    let ctx = await browser.newContext({ viewport: { width: 390, height: 900 } });
    let page = await ctx.newPage();
    page.on("pageerror", (e) => errors.push(`JS: ${String(e).slice(0, 140)}`));
    page.on("console", (m) => {
      if (m.type() === "error") errors.push(`console: ${m.text().slice(0, 140)}`);
    });

    await page.goto(`${BASE}/member.html?as=${encodeURIComponent(WHO)}`);
    let asked = true;
    try {
      await page.waitForSelector("[data-pick-club]", { timeout: 25000 });
    } catch (e) {
      asked = false;
    }
    report("有兩隊以上就先問要看哪一隊", asked ? [] : ["沒有出現選擇畫面"]);

    if (asked) {
      // The spinner has to actually be a circle. An <i> is inline, where
      // the width and height .spinner sets are ignored, so without a
      // `display` it is a zero-width sliver. Only measuring the box
      // catches that: the element is present and carries the right class
      // either way, so every existence check passes while it looks broken.
      const box = await page
        .$eval("[id^=pick-when-] .spinner", (el) => {
          const r = el.getBoundingClientRect();
          return { w: Math.round(r.width), h: Math.round(r.height) };
        })
        .catch(() => null);
      report("轉圈是圓的，不是一條線", [
        ...(box ? [] : ["找不到轉圈"]),
        ...(box && box.w >= 10 && box.h >= 10
          ? []
          : [`尺寸不對，應該接近 15x15：${JSON.stringify(box)}`]),
      ]);

      // The sub-line is the reason for choosing rather than a decoration:
      // it must actually arrive, not sit on its spinner.
      await page.waitForTimeout(4000);
      const subs = await page.$$eval("[id^=pick-when-]", (es) =>
        es.map((e) => e.textContent.trim())
      );
      const spinning = await page.$$eval("[id^=pick-when-] .spinner", (s) => s.length);
      report("每一隊都說得出下一場是什麼時候", [
        ...(spinning === 0 ? [] : [`${spinning} 個還在轉圈`]),
        ...(subs.every((s) => s.length > 0) ? [] : [`有空白的：${JSON.stringify(subs)}`]),
      ]);

      const first = await page.$eval("[data-pick-club]", (b) => b.getAttribute("data-pick-club"));
      await page.click(`[data-pick-club="${first}"]`);
      await page.waitForSelector("#month-cal:not([hidden])", { timeout: 25000 });
      const landed = await page.evaluate(() => localStorage.getItem("vf_club"));
      report("點了哪一隊就看哪一隊", [
        ...(landed === first ? [] : [`點了 ${first}，記住的卻是 ${landed}`]),
      ]);

      // A remembered club must be used on reload rather than asking
      // again. Same context on purpose: a fresh one would have empty
      // storage.
      await page.reload();
      await page.waitForFunction(
        () =>
          document.querySelector("[data-pick-club]") ||
          document.querySelector("#month-cal:not([hidden])"),
        null,
        { timeout: 25000 }
      );
      await page.waitForTimeout(400);
      const askedAgain = (await page.$$("[data-pick-club]")).length;
      report("選過之後重新整理就不再問", [
        ...(askedAgain === 0 ? [] : ["已經選過了，重整後又跳出選擇畫面"]),
      ]);
    }
    await ctx.close();

    // --- arriving with a club already chosen: do not ask ---
    ctx = await browser.newContext({ viewport: { width: 390, height: 900 } });
    page = await ctx.newPage();
    page.on("pageerror", (e) => errors.push(`JS: ${String(e).slice(0, 140)}`));
    const named = String(clubs[0].id);
    await page.goto(`${BASE}/member.html?as=${encodeURIComponent(WHO)}&club=${named}`);
    // Wait for whichever screen wins, not for the calendar specifically.
    // Waiting on the calendar meant that when the picker wrongly
    // appeared — the exact regression this asserts — renderClubPicker had
    // hidden #month-cal, the wait timed out, and the thrown error killed
    // the run before report() could say what went wrong. The check
    // detected the bug and then crashed instead of describing it.
    await page.waitForFunction(
      () =>
        document.querySelector("[data-pick-club]") ||
        document.querySelector("#month-cal:not([hidden])"),
      null,
      { timeout: 25000 }
    );
    await page.waitForTimeout(500);
    const shown = (await page.$$("[data-pick-club]")).length;
    const url = page.url();
    report("帶著 ?club= 進來就不要再問", [
      ...(shown === 0 ? [] : ["已經選好球隊了，卻還是跳出選擇畫面"]),
      ...(url.includes("club=") ? [`參數沒有從網址清掉：${url}`] : []),
    ]);
    await ctx.close();

    // While choosing, the screen must not belong to a club yet: a club id
    // left in localStorage must not show the 會員／管理 nav or the club's name
    // before a choice is made. The remembered club has to be planted
    // first, so this gets a context of its own.
    const organised = clubs.find((c) => c.role === "organizer") || clubs[0];
    ctx = await browser.newContext({ viewport: { width: 390, height: 900 } });
    await ctx.addInitScript((id) => localStorage.setItem("vf_club", String(id)), organised.id);
    page = await ctx.newPage();
    page.on("pageerror", (e) => errors.push(`JS: ${String(e).slice(0, 140)}`));
    await page.goto(`${BASE}/member.html?as=${encodeURIComponent(WHO)}&pick=1`);
    await page.waitForSelector("[data-pick-club]", { timeout: 25000 });
    // Long enough for the late repaint: the nav and the chip are drawn
    // again once the season callback fires, which is the moment this bug
    // actually appears.
    await page.waitForTimeout(2500);
    const leftover = await page.evaluate(() => {
      const shown = (id) => {
        const el = document.getElementById(id);
        return !!el && !el.hidden && el.getBoundingClientRect().height > 0;
      };
      return {
        nav: shown("context-switch"),
        chip: (document.getElementById("club-chip-name") || {}).textContent || "",
      };
    });
    report("還在問要看哪一隊的時候，畫面上不該有某一隊的東西", [
      ...(leftover.nav ? ["會員／管理切換列還在"] : []),
      ...(leftover.chip && leftover.chip !== "選擇球隊"
        ? [`上方球隊按鈕已經寫著「${leftover.chip}」`]
        : []),
    ]);
    await ctx.close();

    // --- the 我的帳務 chip belongs to the club on screen ---
    //
    // Choosing a club on this screen does not reload the page, so a
    // ledger loaded before the choice was for whichever club was
    // remembered, or for none. Checked both ways: nothing remembered, and
    // a different club remembered than the one chosen.
    const chipMatchesLedger = (p) =>
      p.evaluate(async () => {
        await new Promise((r) => setTimeout(r, 2500));
        const res = await fetch(
          `${apiBase()}/clubs/${currentClubId()}/players/${myPlayerId}/ledger`,
          {
            headers: authHeader(),
          }
        );
        const n = ledgerUpTo(await res.json(), currentSeason).total;
        const want = n === 0 ? "已結清" : n > 0 ? `餘額 +$${n}` : `應繳 $${Math.abs(n)}`;
        const chip = document.getElementById("balance-chip");
        const got = chip.hidden
          ? "（沒有顯示）"
          : chip.querySelector(".bc-value").textContent.replace("›", "").trim();
        return got === want ? [] : [`帳務顯示「${got}」，這一隊的帳是「${want}」`];
      });
    for (const [label, remembered, chosen] of [
      ["沒記住球隊，選了第一隊", null, clubs[0]],
      ["記住一隊，從選單換到另一隊", clubs[0], clubs[1]],
    ]) {
      ctx = await browser.newContext({ viewport: { width: 390, height: 900 } });
      if (remembered) {
        await ctx.addInitScript((id) => localStorage.setItem("vf_club", String(id)), remembered.id);
      }
      page = await ctx.newPage();
      page.on("pageerror", (e) => errors.push(`JS: ${String(e).slice(0, 140)}`));
      await page.goto(`${BASE}/member.html?as=${encodeURIComponent(WHO)}&pick=1`);
      await page.click(`[data-pick-club="${chosen.id}"]`, { timeout: 25000 });
      await page.waitForSelector("#hero-wrap .hero, #hero-wrap .empty-state", { timeout: 25000 });
      report(`帳務跟著選的球隊：${label}`, await chipMatchesLedger(page));
      await ctx.close();
    }

    report("沒有 console 錯誤", errors);
  } finally {
    await browser.close();
  }

  console.log(failed ? `\n${failed} 項有問題。` : "\n該問的時候問，不該問的時候不問。");
  process.exit(failed ? 1 : 0);
})();
