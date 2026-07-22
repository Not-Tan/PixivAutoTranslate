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
