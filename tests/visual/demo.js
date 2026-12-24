// The public demo: the backend starts inside the browser, both people can
// use the app, and nothing reaches LINE, the real API or this site's own
// storage.
//
//     uv run python scripts/build_demo.py build/demo
//     uv run python -m http.server 5600 --directory build/demo
//     node tests/visual/demo.js             (or give the published address)
//
// Needs no server, database or seed data of ours, only the internet: Python
// itself comes from a CDN. BROWSER=webkit runs it in Safari's engine.

const playwright = require("playwright");

const URL_ = process.argv[2] || "http://localhost:5600/";
const ENGINE = process.env.BROWSER || "chromium";
const EXPECTED_HOSTS = [
  new URL(URL_).hostname,
  "cdn.jsdelivr.net",
  "fonts.googleapis.com",
  "fonts.gstatic.com",
];

const problems = [];
function check(name, passed, detail) {
  console.log(`${passed ? "ok  " : "FAIL"} ${name}${passed ? "" : `\n       ${detail}`}`);
  if (!passed) problems.push(name);
}

async function launch() {
  try {
    return await playwright[ENGINE].launch();
  } catch (e) {
    if (ENGINE !== "chromium") throw e;
    return playwright.chromium.launch({ channel: "msedge" });
  }
}

function watch(page) {
  page.on("pageerror", (e) => problems.push(`JS: ${String(e).slice(0, 200)}`));
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.protocol.startsWith("http") && !EXPECTED_HOSTS.includes(url.hostname)) {
      problems.push(`reached ${url.hostname}`);
    }
  });
  page.on("dialog", (dialog) => dialog.accept());
}

(async () => {
  const browser = await launch();
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  watch(page);
  const app = page.frameLocator("#screen");
  const shows = (text) =>
    app
      .getByText(text)
      .first()
      .waitFor({ timeout: 15000 })
      .then(() => true)
      .catch(() => false);

  const started = Date.now();
  await page.goto(URL_);
  const ready = await page
    .locator("#screen")
    .waitFor({ timeout: 120000 })
    .then(() => true)
    .catch(() => false);
  check("the backend starts", ready, await page.locator("#starting").innerText());
  console.log(`       after ${((Date.now() - started) / 1000).toFixed(1)} s`);

  if (ready) {
    await app.getByRole("button", { name: "請假", exact: true }).first().click();
    check("a leave is filled from the queue", await shows("已由候補遞補"), "no 遞補 message");
    await app.getByRole("button", { name: "取消請假" }).first().click();
    const back = app.getByRole("button", { name: "請假", exact: true }).first();
    await back.waitFor({ timeout: 15000 }).catch(() => {});
    check("a leave can be taken back", await back.isVisible(), "請假 did not come back");

    await page.getByRole("button", { name: "管理員" }).click();
    check("the organizer's side opens", await shows("名單與請假"), "no 總覽");
    await app.getByRole("link", { name: "帳務", exact: true }).first().click();
    check("the organizer's pages lead to each other", await shows("季末結算"), "no 帳務 tabs");

    await page.getByRole("button", { name: "還原初始資料" }).click();
    check("the reset starts over", await shows("名單與請假"), "no 總覽 after the reset");
  }

  const stored = await page.evaluate(() => localStorage.length + sessionStorage.length);
  check("this site's own storage is left alone", stored === 0, `${stored} entries`);
  const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  check("nothing sticks out sideways on a phone", over <= 0, `${over}px`);

  await browser.close();
  for (const problem of problems) console.log(`PROBLEM ${problem}`);
  process.exit(problems.length ? 1 : 0);
})();
