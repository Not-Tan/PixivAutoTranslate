const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const workId = "123456789";
const originals = [0, 1, 2].map((page) =>
  `https://i.pximg.net/img-original/img/2026/01/01/00/00/00/${workId}_p${page}.${page === 1 ? "jpg" : "png"}`
);

function harness({ failPage = null, interrupted = false, blobFactory } = {}) {
  const requests = [], anchors = [], revoked = [], searched = [];
  const context = {
    URL, Blob, AbortSignal, Date, setTimeout, Promise,
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../original-downloads.js"), "utf8"), context);
  let objectUrlCount = 0;
  const documentRef = {
    body: { append(anchor) { anchors.push(anchor); } },
    createElement(tag) {
      assert.equal(tag, "a");
      return { style: {}, click() {}, remove() {} };
    },
  };
  const request = {
    workId,
    expectedPages: 3,
    originalUrls: originals,
    fetchImpl: async (url, options) => {
      requests.push({ url: String(url), options });
      if (String(url) === failPage) return { ok: false, status: 403 };
      return {
        ok: true,
        blob: async () => blobFactory ? blobFactory(url) : new Blob(["image bytes"], { type: "image/png" }),
      };
    },
    downloadsApi: {
      search: async (query) => {
        searched.push(query);
        return [{ state: interrupted ? "interrupted" : "complete", error: interrupted ? "SERVER_FORBIDDEN" : undefined }];
      },
    },
    documentRef,
    urlApi: {
      createObjectURL: () => `blob:pixiv-test/${++objectUrlCount}`,
      revokeObjectURL: (url) => revoked.push(url),
    },
    onProgress() {},
  };
  return { api: context.PixivAutoTranslateOriginalDownloads, request, requests, anchors, revoked, searched };
}

(async () => {
  const fixture = harness();
  const result = await fixture.api.downloadWork(fixture.request);
  assert.equal(result.downloadCount, 3);
  assert.equal(result.workId, workId);
  assert.equal(fixture.requests.length, 3, "One original is fetched and saved at a time");
  assert.deepEqual(fixture.requests.map(({ url }) => url), originals);
  assert.ok(fixture.requests.every(({ options }) =>
    options.credentials === "include" && options.redirect === "error" && options.cache === "no-store" && options.signal));
  assert.deepEqual(fixture.anchors.map(({ download }) => download), [
    `pixiv-${workId}-p001-original.png`,
    `pixiv-${workId}-p002-original.jpg`,
    `pixiv-${workId}-p003-original.png`,
  ]);
  assert.deepEqual(fixture.searched.map(({ url }) => url), [1, 2, 3].map((page) => `blob:pixiv-test/${page}`));
  assert.deepEqual(fixture.revoked, [1, 2, 3].map((page) => `blob:pixiv-test/${page}`));

  for (const [request, expectedError] of [
    [{ expectedPages: 4 }, /returned 3 of 4 pages/],
    [{ originalUrls: ["https://evil.test/image.png", originals[1], originals[2]] }, /valid original/],
    [{ originalUrls: [originals[1], originals[0], originals[2]] }, /valid original/],
  ]) {
    const bad = harness();
    await assert.rejects(bad.api.downloadWork({ ...bad.request, ...request }), expectedError);
    assert.equal(bad.requests.length, 0, "Validate every page URL before starting downloads");
    assert.equal(bad.anchors.length, 0);
  }

  const rejected = harness({ failPage: originals[1] });
  await assert.rejects(rejected.api.downloadWork(rejected.request),
    /Downloaded 1 of 3 original pages before page 2 failed: Pixiv rejected original page 2 \(HTTP 403\)/);
  assert.equal(rejected.anchors.length, 1);

  const badMime = harness({ blobFactory: async () => ({ type: "text/html", size: 12 }) });
  await assert.rejects(badMime.api.downloadWork(badMime.request), /did not return an image/);
  assert.equal(badMime.anchors.length, 0);

  const oversized = harness({ blobFactory: async () => ({ type: "image/png", size: 65 * 1024 * 1024 }) });
  await assert.rejects(oversized.api.downloadWork(oversized.request), /64 MiB safe download limit/);
  assert.equal(oversized.anchors.length, 0);

  const interruptedDownload = harness({ interrupted: true });
  await assert.rejects(interruptedDownload.api.downloadWork(interruptedDownload.request), /Chrome stopped the download \(SERVER_FORBIDDEN\)/);
  assert.deepEqual(interruptedDownload.revoked, ["blob:pixiv-test/1"]);

  console.log("Original downloads: Pixiv image fetch, named Blob saves, sequential completion, URL validation, size/type checks, partial failure and cleanup passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
