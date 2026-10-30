const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { currentPage } = require("../export-context.js");

const workId = "137104895";
const sender = { id: "extension-id", url: "chrome-extension://extension-id/popup.html" };
const rect = (top, bottom) => ({ left: 0, right: 480, top, bottom });
const image = (page, top = 0, bottom = 720) => ({
  url: `https://i.pximg.net/img-original/img/x/${workId}_p${page}.jpg`, rect: rect(top, bottom),
});
const viewport = { width: 1000, height: 800 };
assert.equal(currentPage(workId, [image(0, -700, 20), image(2, 30, 750)], viewport), 2);
assert.equal(currentPage(workId, [image(1, 900, 1620)], viewport), null);
assert.equal(currentPage(workId, [{ ...image(0), url: "https://evil.test/img-original/137104895_p0.jpg" }], viewport), null);
assert.equal(currentPage(workId, [{ ...image(0), url: "https://i.pximg.net/img-original/999_p0.jpg" }], viewport), null);
assert.equal(currentPage(workId, [{ ...image(0), url: `https://i.pximg.net/c/1200x1200_90_webp/img-master/img/x/${workId}_p10_master1200.jpg` }], viewport), 10);

function manifest() {
  return { protocol_version: 3, export_version: 1, work_id: workId,
    pages: [{ page_index: 0, size_bytes: 100, partial: false }, { page_index: 2, size_bytes: 150, partial: true }],
    expected_pages: 4, missing_pages: [1, 3] };
}

function harness({ payload = manifest(), status = 200, backendUrl = "http://127.0.0.1:8000", failFetch = false, failDownload = false } = {}) {
  let listener;
  const downloads = [], requests = [], timeouts = [];
  const context = {
    URL, performance, Blob,
    AbortSignal: { timeout: (ms) => { timeouts.push(ms); return AbortSignal.timeout(ms); } },
    chrome: {
      runtime: { id: sender.id, getURL: (name) => `chrome-extension://${sender.id}/${name}`,
        onInstalled: { addListener() {} }, onMessage: { addListener(fn) { listener = fn; } } },
      storage: { local: { get: async () => ({ backendUrl }) } },
      downloads: { download: async (options) => {
        if (failDownload) throw new Error("Download permission denied");
        downloads.push(options); return 42;
      } },
    },
    fetch: async (url, options) => {
      requests.push({ url: String(url), options });
      if (failFetch) throw new Error("Network error");
      return { ok: status === 200, status, json: async () => payload };
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../service-worker.js"), "utf8"), context);
  return { downloads, requests, timeouts,
    send: (overrides = {}, source = sender) => new Promise((resolve) => {
      const accepted = listener({ type: "PIXIV_AT_EXPORT", kind: "work", workId, pageIndex: 0, expectedPages: 4, ...overrides }, source, resolve);
      if (!accepted) resolve({ ignored: true });
    }),
  };
}

(async () => {
  const work = harness();
  const reply = await work.send();
  assert.equal(reply.ok, true);
  assert.match(reply.warning, /2 page\(s\) missing/);
  assert.match(reply.warning, /partially translated/);
  assert.equal(work.requests.length, 1, "Export must not submit images or contact Ollama");
  assert.equal(work.requests[0].url, `http://127.0.0.1:8000/v1/exports/${workId}?expected_pages=4`);
  assert.equal(work.requests[0].options.redirect, "error");
  assert.equal(work.timeouts[0], 10000);
  assert.equal(work.downloads[0].filename, `Pixiv AutoTranslate/pixiv-${workId}-translated.zip`);
  assert.equal(work.downloads[0].conflictAction, "uniquify", "Exports must not overwrite earlier downloads");
  assert.equal(work.downloads[0].url, `http://127.0.0.1:8000/v1/exports/${workId}/download?expected_pages=4`);

  const single = harness();
  const saved = await single.send({ kind: "page", pageIndex: 2 });
  assert.equal(saved.ok, true);
  assert.equal(single.downloads[0].filename, `Pixiv AutoTranslate/pixiv-${workId}-p003-translated.png`);
  assert.match(single.downloads[0].url, /page_index=2/);
  assert.match(saved.warning, /partially/);

  for (const [options, message, error] of [
    [{}, { kind: "page", pageIndex: 1 }, /No saved PNG/],
    [{ payload: { ...manifest(), pages: [] } }, {}, /No saved PNG/],
    [{ status: 404 }, {}, /Restart the updated backend/],
    [{ failFetch: true }, {}, /Cannot reach the backend/],
    [{ payload: { ...manifest(), protocol_version: 2 } }, {}, /protocol mismatch/],
    [{ payload: { ...manifest(), work_id: "999" } }, {}, /Unexpected export response/],
    [{ payload: { ...manifest(), pages: [{ size_bytes: 600 * 1024 * 1024 }] } }, {}, /512 MiB/],
    [{ backendUrl: "https://example.com" }, {}, /loopback/],
    [{ failDownload: true }, {}, /permission denied/],
    [{}, { workId: "../123" }, /Open a Pixiv/],
    [{}, { kind: "page", pageIndex: -1 }, /Scroll to/],
  ]) {
    const fixture = harness(options);
    const failed = await fixture.send(message);
    assert.equal(failed.ok, false);
    assert.match(failed.error, error);
    assert.equal(fixture.downloads.length, 0);
  }
  const unknown = harness({ payload: { ...manifest(), expected_pages: null, missing_pages: null } });
  assert.match((await unknown.send()).warning, /may be incomplete/);
  const untrusted = harness();
  assert.equal((await untrusted.send({}, { ...sender, url: "https://www.pixiv.net/en/artworks/1" })).ignored, true);
  assert.equal(untrusted.requests.length, 0);
  console.log("exports: page selection, PNG/ZIP downloads, ordering names, warnings, permission/errors, and popup-only access passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
