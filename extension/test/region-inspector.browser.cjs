// Run with Playwright available through NODE_PATH; uses only intercepted fixtures.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

(async () => {
  const browser = await chromium.launch({ headless: true, channel: process.env.PIXIV_TEST_BROWSER || "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 860 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => {
      if (route.request().url().includes("i.pximg.net")) return route.fulfill({ contentType: "image/svg+xml", body:
        '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="720"><rect width="480" height="720" fill="#cadbc9"/><rect x="40" y="40" width="160" height="240" fill="white"/><text x="55" y="80" font-size="22">森は危険</text><text x="330" y="500" font-size="22">エミリア</text></svg>' });
      return route.fulfill({ contentType: "text/html", body: '<html><head><meta id="meta-preload-data" content=\'{"illust":{"1":{"pageCount":1}}}\'></head><body style="margin:28px"><img src="https://i.pximg.net/img-master/img/2026/01/01/00/00/00/1_p0_master1200.jpg" width="480" height="720"></body></html>' });
    });
    await page.addInitScript(() => {
      // Open shadow roots only in the test to allow semantic assertions.
      const attach = Element.prototype.attachShadow;
      Element.prototype.attachShadow = function (options) { return attach.call(this, { ...options, mode: "open" }); };
      window.sent = [];
      window.fixture = { source_url: "https://i.pximg.net/img-original/fixture.png", image_width: 480, image_height: 720, rendered_image_available: false, regions: [
        { id: "region-1", source_text: "森は危険", translated_text: "The forest is dangerous.", confidence: .95, recognition_provider: "paddleocr", translation_status: "translated", source_bbox: { x: .08, y: .05, width: .34, height: .34 }, overlay_bbox: { x: .08, y: .05, width: .34, height: .34 } },
        { id: "region-2", source_text: "エミリア", translated_text: "", confidence: .62, recognition_provider: "mangaocr", translation_status: "failed", translation_error: "Needs review", source_bbox: { x: .65, y: .62, width: .3, height: .25 }, overlay_bbox: { x: .65, y: .62, width: .3, height: .25 } },
      ] };
      window.chrome = { runtime: { onMessage: { addListener(fn) { window.receive = fn; } }, async sendMessage(message) {
        window.sent.push(message);
        if (message.type === "PIXIV_AT_EDIT_REGION") {
          const region = window.fixture.regions.find((r) => r.id === message.regionId);
          if (message.action === "source") { region.original_source_text = region.source_text; region.source_text = message.text; }
          region.translated_text = message.action === "translation" ? message.text : "Emilia is here.";
          region.translation_status = "edited"; region.translation_error = null;
        }
        return { ok: true, job: { id: "a".repeat(32), status_url: "/v1/jobs/fixture", rendered_url: "/v1/jobs/fixture/rendered", protocol_version: 3 } };
      } }, storage: { local: { get: async (defaults) => ({ ...defaults, autoTranslate: false, prefetchPages: 0 }) } } };
      window.fetch = async (url) => String(url).includes("/ajax/illust/1/pages")
        ? { ok: true, json: async () => ({ error: false, body: [{ urls: { original: "https://i.pximg.net/img-original/img/2026/01/01/00/00/00/1_p0.png" } }] }) }
        : String(url).endsWith("/rendered")
          ? { ok: true, blob: async () => new Blob(['<svg xmlns="http://www.w3.org/2000/svg" width="480" height="720"><rect width="480" height="720" fill="#cadbc9"/><text x="35" y="75">Translated raster fixture</text></svg>'], { type: "image/svg+xml" }) }
          : { ok: true, json: async () => ({ protocol_version: 3, stage: "completed", revision: 9, result: structuredClone(window.fixture) }) };
    });
    await page.goto("https://www.pixiv.net/en/artworks/1");
    for (const name of ["text-fit", "raster-loader", "job-watcher", "image-visibility", "prefetch", "page-count", "export-context", "batch", "region-inspector", "content-script"]) {
      await page.addScriptTag({ path: path.join(__dirname, "..", `${name}.js`) });
    }
    await page.evaluate(() => window.receive({ type: "PIXIV_AT_TRANSLATE_VISIBLE" }, {}, () => {}));
    const exportContext = await page.evaluate(() => new Promise((resolve) => window.receive({ type: "PIXIV_AT_EXPORT_CONTEXT" }, {}, resolve)));
    assert.deepEqual(exportContext, { ok: true, workId: "1", pageIndex: 0, expectedPages: 1,
      originalUrls: ["https://i.pximg.net/img-original/img/2026/01/01/00/00/00/1_p0.png"] });
    await page.getByRole("button", { name: "Inspect text", exact: true }).click();
    await page.getByLabel("Text region", { exact: true }).selectOption("region-2");
    assert.equal(await page.getByLabel("Recognized Japanese", { exact: true }).inputValue(), "エミリア");
    assert.equal(await page.locator(".region").count(), 1, "Failed region must not receive a DOM cover");
    await page.getByLabel("English translation", { exact: true }).fill("Emilia");
    await page.getByRole("button", { name: "Save English", exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-pixiv-auto-translate="inspector"]').shadowRoot.getElementById("save").disabled === false);
    assert.equal(await page.getByLabel("English translation", { exact: true }).inputValue(), "Emilia");
    assert.equal(await page.locator(".region").count(), 2);
    assert.equal(await page.locator(".status.warning").textContent(), "Cleaned image unavailable; showing text overlays.");
    await page.getByLabel("Recognized Japanese", { exact: true }).fill("エミリアです");
    await page.getByRole("button", { name: "Correct OCR & translate" }).click();
    await page.waitForFunction(() => document.querySelector('[data-pixiv-auto-translate="inspector"]').shadowRoot.getElementById("save").disabled === false);
    const sent = await page.evaluate(() => window.sent);
    assert.equal(sent[1].regionId, "region-2");
    assert.equal(sent[1].action, "translation");
    assert.equal(sent[1].imageUrl, "https://i.pximg.net/img-original/fixture.png", "Edits must reuse the completed job's original, not the displayed preview");
    assert.equal(sent[2].action, "source");
    assert.equal(sent[2].text, "エミリアです");
    assert.equal(await page.evaluate(() => window.fixture.regions[0].translated_text), "The forest is dangerous.");
    if (process.env.PIXIV_TEST_SCREENSHOT) await page.screenshot({ path: process.env.PIXIV_TEST_SCREENSHOT });
    await page.getByRole("button", { name: "Retry translation", exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-pixiv-auto-translate="inspector"]').shadowRoot.getElementById("save").disabled === false);
    await page.getByRole("button", { name: "Close text inspector" }).click();
    assert.equal(await page.locator(".review-hit").count(), 0);
    await page.evaluate(() => {
      window.fixture.rendered_image_available = true;
      window.receive({ type: "PIXIV_AT_TRANSLATE_VISIBLE" }, {}, () => {});
    });
    await page.waitForFunction(() => document.querySelector('[data-pixiv-auto-translate="overlay"]').shadowRoot.querySelector(".raster"));
    await page.getByRole("button", { name: "Inspect text", exact: true }).click();
    await page.getByRole("button", { name: "Inspect region 2", exact: true }).click();
    assert.equal(await page.getByLabel("English translation", { exact: true }).inputValue(), "Emilia is here.");
    await page.getByRole("button", { name: "Close text inspector" }).click();
    assert.deepEqual(errors, []);
    console.log("Inspector browser smoke: partial DOM display, raster inspection, selection, saved English, OCR correction, retry, and close passed.");
  } finally { await browser.close(); }
})().catch((error) => { console.error(error); process.exitCode = 1; });
