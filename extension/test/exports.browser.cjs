// Headless popup smoke; all browser APIs and HTTP responses are local fixtures.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

(async () => {
  const browser = await chromium.launch({ headless: true, channel: process.env.PIXIV_TEST_BROWSER || "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 330, height: 600 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => {
      const name = new URL(route.request().url()).pathname.slice(1);
      if (!["popup.html", "popup.js", "popup.css"].includes(name)) return route.abort();
      return route.fulfill({ body: fs.readFileSync(path.join(__dirname, "..", name)),
        contentType: name.endsWith("js") ? "application/javascript" : name.endsWith("css") ? "text/css" : "text/html" });
    });
    await page.addInitScript(() => {
      window.exports = [];
      window.failExport = false;
      window.chrome = {
        runtime: { getManifest: () => ({ version: "0.7.0" }), sendMessage: async (message) => {
          window.exports.push(message);
          return window.failExport ? { ok: false, error: "No saved PNG is available. Translate the page first." }
            : { ok: true, filename: message.kind === "page" ? "pixiv-123-p002-translated.png" : "pixiv-123-translated.zip",
                warning: message.kind === "work" ? "2 saved page(s). 1 page missing; see README.txt in the ZIP." : "" };
        } },
        storage: { local: { get: async (defaults) => defaults, set: async () => {}, remove: async () => {} } },
        tabs: { query: async () => [{ id: 1, url: "https://www.pixiv.net/en/artworks/123#1" }],
          sendMessage: async (_id, message) => message.type === "PIXIV_AT_EXPORT_CONTEXT"
            ? { ok: true, workId: "123", pageIndex: 1, expectedPages: 3 }
            : { state: { active: false }, work: { ok: true, total: 3 } } },
      };
    });
    await page.goto("http://127.0.0.1:9876/popup.html");
    await page.getByRole("button", { name: "Save current page (PNG)", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("#exportStatus").textContent.includes("p002-translated.png"));
    assert.equal(await page.evaluate(() => window.exports[0].pageIndex), 1);
    await page.getByRole("button", { name: "Export saved pages (ZIP)", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("#exportStatus").textContent.includes("1 page missing"));
    assert.equal(await page.evaluate(() => window.exports[1].kind), "work");
    assert.equal(await page.getByRole("link", { name: "LocalSend", exact: true }).getAttribute("href"), "https://localsend.org/");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    if (process.env.PIXIV_EXPORT_SCREENSHOT) {
      fs.mkdirSync(path.dirname(process.env.PIXIV_EXPORT_SCREENSHOT), { recursive: true });
      await page.screenshot({ path: process.env.PIXIV_EXPORT_SCREENSHOT, fullPage: true });
    }
    await page.evaluate(() => window.failExport = true);
    await page.getByRole("button", { name: "Export saved pages (ZIP)", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("#exportStatus").textContent.includes("No saved PNG"));
    assert.equal(await page.getByRole("button", { name: "Export saved pages (ZIP)", exact: true }).isEnabled(), true);
    assert.deepEqual(errors, []);
    console.log("Export popup browser smoke: PNG, ZIP, missing-page warning, error recovery, LocalSend link, and narrow layout passed.");
  } finally { await browser.close(); }
})().catch((error) => { console.error(error); process.exitCode = 1; });
