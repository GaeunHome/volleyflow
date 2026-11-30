const { mkdir, writeFile } = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require("playwright");

const BASE = "http://localhost:5500";
const API = "http://localhost:8000";
const AS = encodeURIComponent("周恆");
const CLUB = "測試球隊（seed）";
const OUT = path.join(__dirname, "..", "..", "docs", "images");

async function get(route) {
  const response = await fetch(`${API}${route}`, {
    headers: { Authorization: `Bearer dev:${AS}` },
  });
  if (!response.ok) throw new Error(`GET ${route} returned ${response.status}`);
  return response.json();
}

async function capture(page) {
  await page.locator(".spinner:visible").first().waitFor({ state: "hidden" });
  await page.evaluate(() => document.fonts.ready);
  return page.screenshot({ animations: "disabled" });
}

async function main() {
  const club = (await get("/clubs")).find((entry) => entry.name === CLUB);
  if (!club) throw new Error("Run uv run python scripts/seed_dev.py first.");
  const seasons = await get(`/clubs/${club.id}/seasons`);
  if (seasons.length !== 1) throw new Error("The seed club must have one season. Reseed it first.");
  const season = await get(`/seasons/${seasons[0].id}`);

  // The middle game can be inside the server's change deadline. Use the
  // following game and show it as next by fixing the browser clock.
  const game = season.games[Math.floor(season.games.length / 2) + 1];
  if (game?.status !== "scheduled" || game.past_deadline) {
    throw new Error("Reseed to restore the sample game.");
  }
  const now = new Date(`${game.date}T08:00:00+08:00`);
  now.setUTCDate(now.getUTCDate() - 1);

  const browser = await chromium.launch({
    channel: "msedge",
    args: ["--host-resolver-rules=MAP volleyflow.onrender.com ~NOTFOUND"],
  });
  const shots = new Map();
  try {
    const context = await browser.newContext({
      viewport: { width: 390, height: 844 },
      deviceScaleFactor: 2,
      colorScheme: "light",
      reducedMotion: "reduce",
      locale: "zh-TW",
      timezoneId: "Asia/Taipei",
    });
    await context.addInitScript((id) => localStorage.setItem("vf_club", String(id)), club.id);
    const page = await context.newPage();
    await page.clock.setFixedTime(now);

    await page.goto(`${BASE}/member.html?as=${AS}`, { waitUntil: "domcontentloaded" });
    const rosterButton = page.locator(`#hero-wrap[data-hero-game-id="${game.id}"] .hero-more`);
    await rosterButton.waitFor();
    await page.locator("#month-cal .mcal-title").waitFor();
    await page.locator("#balance-chip").waitFor();
    shots.set("member.png", await capture(page));

    await rosterButton.click();
    const sheet = page.locator("#game-sheet-backdrop");
    await sheet.locator('button[data-gd-tab="attending"][aria-selected="true"]').waitFor();
    await sheet.locator('[data-gd-panel="attending"] .att-row').first().waitFor();
    shots.set("roster.png", await capture(page));

    await page.goto(`${BASE}/organizer-ledger.html?as=${AS}`, { waitUntil: "domcontentloaded" });
    await page.locator('#ledger-tabs [data-tab="fee"]').click();
    await page.locator('#ledger-tabs [data-tab="fee"].on').waitFor();
    await page
      .locator("#fee-collected")
      .filter({ hasText: /^\$\d+ \/ \$[1-9]\d*$/ })
      .waitFor();
    shots.set("ledger.png", await capture(page));
  } finally {
    await browser.close();
  }

  await mkdir(OUT, { recursive: true });
  await Promise.all(
    [...shots].map(async ([name, png]) => {
      await writeFile(path.join(OUT, name), png);
      console.log(`Wrote docs/images/${name}`);
    })
  );
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
