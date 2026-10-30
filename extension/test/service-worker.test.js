const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

let installedListener;
let messageListener;
let removedKey;
let submittedUrl;

global.chrome = {
  runtime: {
    onInstalled: {
      addListener(callback) {
        installedListener = callback;
      },
    },
    onMessage: {
      addListener(callback) {
        messageListener = callback;
      },
    },
  },
  storage: {
    local: {
      get: async () => ({
        backendUrl: "http://127.0.0.1:8000",
        translationMode: "fast",
      }),
      set: async () => {},
      remove: async (key) => {
        removedKey = key;
      },
    },
  },
};

global.fetch = async (url) => {
  const value = String(url);
  if (value.endsWith("/v1/jobs/cache")) return { ok: true, json: async () => ({ protocol_version: 3, cache_hit: false }) };
  if (value.includes("_p99_")) return { ok: false, status: 404 };
  if (value.startsWith("https://i.pximg.net/")) {
    return {
      ok: true,
      blob: async () => new Blob(["image"], { type: "image/png" }),
    };
  }
  submittedUrl = new URL(value);
  return {
    ok: true,
    json: async () => ({
      protocol_version: 3,
      id: "job-1",
      status_url: "/v1/jobs/job-1",
    }),
  };
};

require("../service-worker.js");

(async () => {
  await installedListener();
  assert.equal(removedKey, "translationMode");

  const reply = await new Promise((resolve) => {
    const keptOpen = messageListener(
      {
        type: "PIXIV_AT_SUBMIT_IMAGE",
        imageUrl: "https://i.pximg.net/img-original/example.png",
      },
      {},
      resolve
    );
    assert.equal(keptOpen, true);
  });
  assert.equal(reply.ok, true);
  assert.equal(submittedUrl.searchParams.has("translation_mode"), false);
  assert.equal(submittedUrl.searchParams.has("priority"), false);

  const submit = (message) =>
    new Promise((resolve) => messageListener(message, {}, resolve));
  const prefetched = await submit({
    type: "PIXIV_AT_SUBMIT_IMAGE",
    imageUrl: "https://i.pximg.net/img-master/img/2026/01/01/00/00/00/1_p1_master1200.jpg",
    priority: "prefetch",
  });
  assert.equal(prefetched.ok, true);
  assert.equal(submittedUrl.searchParams.get("priority"), "prefetch");

  const pastLastPage = await submit({
    type: "PIXIV_AT_SUBMIT_IMAGE",
    imageUrl: "https://i.pximg.net/img-master/img/2026/01/01/00/00/00/1_p99_master1200.jpg",
    priority: "prefetch",
  });
  assert.equal(pastLastPage.ok, false);
  assert.equal(pastLastPage.status, 404);

  const correction = await submit({
    type: "PIXIV_AT_EDIT_REGION",
    imageUrl: "https://i.pximg.net/img-original/example.png",
    jobId: "a".repeat(32), regionId: "region-2", action: "source", text: "エミリア & Subaru?",
  });
  assert.equal(correction.ok, true);
  assert.equal(submittedUrl.pathname, `/v1/jobs/${"a".repeat(32)}/regions/region-2`);
  assert.equal(submittedUrl.searchParams.get("text"), "エミリア & Subaru?");
  assert.equal(submittedUrl.searchParams.get("action"), "source");
  const invalidReview = await submit({
    type: "PIXIV_AT_EDIT_REGION", imageUrl: "https://i.pximg.net/img-original/example.png",
    jobId: "../wrong", regionId: "region-2", action: "retry",
  });
  assert.equal(invalidReview.ok, false);

  const popup = fs.readFileSync(
    path.join(__dirname, "..", "popup.html"),
    "utf8"
  );
  assert.doesNotMatch(popup, /translationMode|Fast \(|Quality \(/);
  console.log("service-worker: single-mode submission and stale storage cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
