const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = "https://i.pximg.net/img-master/img/2026/07/22/21/51/02/147511080_p0_master1200.jpg";
const job = { id: "a".repeat(32), protocol_version: 3, status_url: "/v1/jobs/cached", rendered_url: "/v1/jobs/cached/rendered" };
const hit = { protocol_version: 3, cache_hit: true, job };
const json = (value) => ({ ok: true, json: async () => value });
const hang = (signal) => new Promise((_, reject) => {
  if (signal.aborted) reject(signal.reason);
  else signal.addEventListener("abort", () => reject(signal.reason), { once: true });
});

function harness(lookup = () => json(hit)) {
  const calls = [], deadlines = [];
  let listener;
  const context = {
    URL, performance, Date, Blob,
    AbortSignal: { timeout(ms) {
      deadlines.push(ms);
      const controller = new AbortController();
      setTimeout(() => controller.abort(new Error("timed out")), 20);
      return controller.signal;
    } },
    chrome: {
      runtime: { onInstalled: { addListener() {} }, onMessage: { addListener(fn) { listener = fn; } } },
      storage: { local: { get: async () => ({ backendUrl: "http://127.0.0.1:8000" }) } },
    },
    fetch: async (url, options) => {
      url = String(url);
      calls.push({ url, options });
      if (url.endsWith("/v1/jobs/cache")) return lookup(options);
      if (url.includes("/ajax/")) return json({ error: true });
      if (url.startsWith("https://i.pximg.net/")) return { ok: true, blob: async () => new Blob(["source"], { type: "image/png" }) };
      if (url.startsWith("http://127.0.0.1:8000/v1/jobs")) return json({ ...job, id: "b".repeat(32) });
      assert.fail(`Unexpected request: ${url}`);
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../service-worker.js"), "utf8"), context);
  return { calls, deadlines, submit: (extra = {}) => new Promise((resolve) => {
    listener({ type: "PIXIV_AT_SUBMIT_IMAGE", imageUrl: source, imageSize: { width: 822, height: 1200 }, ...extra }, {}, resolve);
  }) };
}

(async () => {
  for (const priority of ["visible", "prefetch"]) {
    const test = harness();
    const cached = await test.submit({ priority });
    assert.equal(cached.ok, true);
    assert.deepEqual(cached.job, job);
    assert.equal(test.calls.length, 1, "A cache hit must not request Pixiv metadata, original/preview bytes, or submit an image");
    const { url, options } = test.calls[0];
    assert.equal(url, "http://127.0.0.1:8000/v1/jobs/cache");
    assert.deepEqual(JSON.parse(options.body), { source_url: source, image_width: 822, image_height: 1200 });
    assert.equal(options.method, "POST");
    assert.equal(options.cache, "no-store");
    assert.equal(options.redirect, "error");
    assert.equal(test.deadlines[0], 3000);
  }

  for (const dimensions of [null, { width: 0, height: 1200 }, { width: 100001, height: 1200 }, { width: 822 }]) {
    const test = harness();
    assert.equal((await test.submit({ imageSize: dimensions })).ok, true);
    assert.deepEqual(JSON.parse(test.calls[0].options.body), { source_url: source });
  }

  for (const fallback of [
    () => json({ protocol_version: 3, cache_hit: false, job: null }),
    () => ({ ok: false, status: 404 }), // Updated extension, old backend.
    () => ({ ok: false, status: 503 }),
    () => { throw new Error("connection reset"); },
    () => ({ ok: true, json: async () => { throw new Error("invalid JSON"); } }),
    (options) => hang(options.signal),
    (options) => ({ ok: true, json: () => hang(options.signal) }),
  ]) {
    const test = harness(fallback);
    const result = await test.submit({ priority: "prefetch" });
    assert.equal(result.ok, true);
    assert.equal(result.job.id, "b".repeat(32));
    assert.equal(test.calls[0].url, "http://127.0.0.1:8000/v1/jobs/cache", "Lookup must precede all Pixiv requests");
    assert.ok(test.calls[1].url.includes("/ajax/"));
    assert.equal(test.calls[2].url, source);
    const submission = test.calls[3];
    assert.equal(new URL(submission.url).searchParams.get("priority"), "prefetch");
    assert.equal(await submission.options.body.text(), "source");
  }

  for (const payload of [
    { ...hit, protocol_version: 2 },
    { ...hit, job: { ...job, protocol_version: 2 } },
    { ...hit, job: null },
  ]) {
    const test = harness(() => json(payload));
    const result = await test.submit();
    assert.equal(result.ok, false);
    assert.match(result.error, /[Rr]estart.*reload.*refresh/);
    assert.equal(test.calls.length, 1, "Bad protocol must not silently trigger an expensive translation");
  }

  const correction = harness(() => assert.fail("Edits must not return an old cached result"));
  assert.equal((await correction.submit({ type: "PIXIV_AT_EDIT_REGION", jobId: job.id, regionId: "region-1", action: "translation", text: "Correction" })).ok, true);
  assert.equal(correction.calls.length, 2);
  assert.equal(correction.calls[0].url, source);
  assert.ok(correction.calls[1].url.includes(`/v1/jobs/${job.id}/regions/region-1`));
  console.log("Cache-first submission: hits skip every source download; misses, bounded failures, protocol checks and edits passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
