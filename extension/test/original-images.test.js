const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const preview = (page = 0) => `https://i.pximg.net/c/1200x1200_90_webp/img-master/img/2026/01/01/00/00/00/123_p${page}_master1200.jpg`;
const original = (page = 0) => `https://i.pximg.net/img-original/img/2026/01/01/00/00/00/123_p${page}.png`;
const imageResponse = (text) => ({ ok: true, blob: async () => new Blob([text], { type: "image/png" }) });

function harness(handler) {
  let listener;
  const calls = [], posts = [], timeouts = [];
  const context = {
    URL, performance, Date, Blob,
    AbortSignal: { timeout(ms) {
      timeouts.push(ms);
      // Short real aborts keep hung metadata/body tests deterministic and fast.
      const controller = new AbortController();
      setTimeout(() => controller.abort(new Error("timed out")), 25);
      return controller.signal;
    } },
    chrome: {
      runtime: { onInstalled: { addListener() {} }, onMessage: { addListener(fn) { listener = fn; } } },
      storage: { local: { get: async () => ({ backendUrl: "http://127.0.0.1:8000" }) } },
    },
    fetch: async (url, options) => {
      url = String(url);
      calls.push(url);
      if (url.endsWith("/v1/jobs/cache")) return { ok: true, json: async () => ({ protocol_version: 3, cache_hit: false }) };
      if (url.startsWith("http://127.0.0.1")) {
        posts.push({ url: new URL(url), body: await options.body.text() });
        return { ok: true, json: async () => ({ id: "a".repeat(32), protocol_version: 3 }) };
      }
      const supplied = await handler?.(url, options);
      if (supplied) return supplied;
      if (url.includes("/ajax/")) return { ok: true, json: async () => ({ error: false, body: [0, 1].map((n) => ({ urls: { original: original(n) } })) }) };
      return imageResponse(url.includes("img-original") ? "full-resolution" : "preview");
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../service-worker.js"), "utf8"), context);
  return { calls, posts, timeouts, submit: (url = preview(), edit = null, imageSize = null) => new Promise((resolve) => {
    listener({ type: edit ? "PIXIV_AT_EDIT_REGION" : "PIXIV_AT_SUBMIT_IMAGE", imageUrl: url, priority: "prefetch", imageSize, ...edit }, {}, resolve);
  }) };
}

const hang = (signal) => new Promise((_, reject) => {
  if (signal.aborted) return reject(signal.reason);
  signal.addEventListener("abort", () => reject(signal.reason), { once: true });
});

(async () => {
  const good = harness();
  const replies = await Promise.all([good.submit(), good.submit(preview(1))]);
  assert.ok(replies.every((r) => r.ok));
  assert.equal(good.calls.filter((u) => u.includes("/ajax/")).length, 1, "Parallel pages share metadata");
  assert.deepEqual(good.posts.map((p) => p.body), ["full-resolution", "full-resolution"]);
  assert.equal(good.posts[1].url.searchParams.get("source_url"), original(1));
  assert.equal(good.posts[1].url.searchParams.get("priority"), "prefetch");
  assert.ok(good.timeouts.includes(3_000) && good.timeouts.includes(8_000));

  const cropped = harness((url) => url.includes("/ajax/") ? { ok: true, json: async () => ({ body: [{ width: 1000, height: 2000, urls: { original: original() } }] }) } : null);
  assert.equal((await cropped.submit(preview(), null, { width: 600, height: 600 })).ok, true);
  assert.equal(cropped.posts[0].body, "preview", "Cropped thumbnail must not get full-page overlay coordinates");
  assert.equal((await cropped.submit(preview(), null, { width: 600, height: 1200 })).ok, true);
  assert.equal(cropped.posts[1].body, "full-resolution");

  for (const value of ["https://example.com/secret.png", original(1), original().replace("/123_", "/999_"), "http://i.pximg.net/image.png", null]) {
    const test = harness((url) => url.includes("/ajax/") ? { ok: true, json: async () => ({ body: [{ urls: { original: value } }] }) } : null);
    assert.equal((await test.submit()).ok, true);
    assert.equal(test.posts[0].body, "preview");
    assert.ok(!test.calls.some((url) => url.includes("example.com")));
  }
  for (const mode of ["metadata404", "metadataHung", "metadataBodyHung", "metadataError", "original404", "originalHung", "bodyHung", "html", "oversize"]) {
    const test = harness((url, options) => {
      if (url.includes("/ajax/")) {
        if (mode === "metadata404") return { ok: false, status: 404 };
        if (mode === "metadataHung") return hang(options.signal);
        if (mode === "metadataBodyHung") return { ok: true, json: () => hang(options.signal) };
        if (mode === "metadataError") return { ok: true, json: async () => ({ error: true, body: [] }) };
      }
      if (url.includes("img-original")) {
        if (mode === "original404") return { ok: false, status: 404 };
        if (mode === "originalHung") return hang(options.signal);
        if (mode === "bodyHung") return { ok: true, blob: () => hang(options.signal) };
        if (mode === "html") return { ok: true, blob: async () => new Blob(["login"], { type: "text/html" }) };
        if (mode === "oversize") return { ok: true, headers: { get: () => String(26 * 1024 * 1024) }, body: { cancel: async () => {} }, blob: () => assert.fail("Oversized original must not be read") };
      }
    });
    assert.equal((await test.submit()).ok, true, mode);
    assert.equal(test.posts[0].body, "preview", mode);
    assert.equal(test.posts[0].url.searchParams.get("source_url"), preview(), mode);
  }
  const end = harness((url) => url.includes("img-master") ? { ok: false, status: 404 } : null);
  assert.equal((await end.submit(preview(99))).status, 404);

  const edit = { jobId: "a".repeat(32), regionId: "region-1", action: "retry" };
  const exact = harness();
  assert.equal((await exact.submit(preview(), edit)).ok, true);
  assert.equal(exact.posts[0].body, "preview", "A preview-based result must not switch to original during an edit");
  assert.equal((await exact.submit(original(), edit)).ok, true);
  assert.equal(exact.posts[1].body, "full-resolution");
  assert.equal(exact.calls.filter((u) => u.includes("/ajax/")).length, 0);
  console.log("Original image selection: metadata, source identity, bounds, aborts, fallback and edits passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
