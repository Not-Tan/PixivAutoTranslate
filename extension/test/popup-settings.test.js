const assert = require("node:assert/strict");

class FakeField {
  constructor() {
    this.value = "";
    this.checked = false;
    this.textContent = "";
    this.disabled = false;
    this.dataset = {};
    this.listeners = new Map();
  }

  addEventListener(name, callback) {
    this.listeners.set(name, callback);
  }

  dispatch(name) {
    this.listeners.get(name)?.();
  }
}

const fields = {
  "#backendUrl": new FakeField(),
  "#autoTranslate": new FakeField(),
  "#showTranslations": new FakeField(),
  "#prefetchPages": new FakeField(),
  "#status": new FakeField(),
  "#version": new FakeField(),
  "#translateVisible": new FakeField(),
  "#translateAll": new FakeField(),
  "#exportPage": new FakeField(),
  "#exportWork": new FakeField(),
  "#downloadOriginals": new FakeField(),
  "#exportStatus": new FakeField(),
};

global.document = {
  querySelector(selector) {
    return fields[selector];
  },
};
// The popup polls for batch progress while it is open; the test drives the
// refreshes it cares about through clicks instead.
global.setInterval = () => 0;

const idleBatch = {
  active: false,
  workId: null,
  total: null,
  done: 0,
  failed: 0,
  settled: 0,
  indeterminate: false,
  outcome: null,
  error: null,
};

let tabs = [];
let sent = [];
let batchReply = { ok: true, state: idleBatch, work: { ok: false, reason: "no-image" } };
let startReply = { ok: true, started: true, total: 24 };
let persisted = null;
let removed = null;
let exported = [];
let originalDownloads = [];
let exportContext = { ok: true, workId: "137104895", pageIndex: 2, expectedPages: 24 };
let exportReply = { ok: true, filename: "pixiv-137104895-translated.zip", warning: "2 page(s) missing." };
global.chrome = {
  runtime: {
    getManifest: () => ({ version: "0.4.1" }),
    sendMessage: async (message) => {
      exported.push(message);
      return exportReply;
    },
  },
  tabs: {
    query: async () => tabs,
    sendMessage: async (_id, message) => {
      sent.push(message);
      if (message.type === "PIXIV_AT_BATCH_STATUS") return batchReply;
      if (message.type === "PIXIV_AT_BATCH_START") return startReply;
      if (message.type === "PIXIV_AT_EXPORT_CONTEXT") return exportContext;
      return { ok: true };
    },
  },
  storage: {
    local: {
      // Like chrome.storage, fill keys that were never saved from the defaults.
      get: async (defaults) => ({
        ...defaults,
        backendUrl: "http://127.0.0.1:8000",
        autoTranslate: true,
        showTranslations: true,
        translationMode: "fast",
      }),
      set: async (settings) => {
        persisted = settings;
      },
      remove: async (key) => {
        removed = key;
      },
    },
  },
};
global.PixivAutoTranslateOriginalDownloads = {
  downloadWork: async (request) => {
    originalDownloads.push(request);
    request.onProgress("Downloading original page 1 of 24…");
    return { downloadCount: request.originalUrls.length, workId: request.workId };
  },
};

require("../popup.js");

const settle = async (turns = 12) => {
  for (let turn = 0; turn < turns; turn += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
};

(async () => {
  await settle();
  assert.equal(removed, "translationMode");
  assert.match(fields["#version"].textContent, /0\.4\.1.*protocol 3/);

  fields["#autoTranslate"].checked = false;
  fields["#autoTranslate"].dispatch("change");
  await settle();

  assert.equal("translationMode" in persisted, false);
  assert.equal(fields["#status"].textContent, "Saved");

  assert.equal(fields["#prefetchPages"].value, "2");
  fields["#prefetchPages"].value = "1";
  fields["#prefetchPages"].dispatch("change");
  await settle();
  assert.equal(persisted.prefetchPages, 1);

  // Away from an artwork page there is nothing to translate in bulk.
  assert.equal(fields["#translateAll"].disabled, true);
  assert.equal(fields["#translateAll"].textContent, "Translate all pages");
  assert.equal(fields["#status"].textContent, "Saved", "an action message outranks the hint");

  // A content script from before this version has no batch listener, so the
  // port closes without a reply. That must not be reported as a wrong page.
  tabs = [{ id: 7, url: "https://www.pixiv.net/en/artworks/137104895" }];
  const workingSendMessage = chrome.tabs.sendMessage;
  chrome.tabs.sendMessage = async (_id, message) => {
    sent.push(message);
    if (message.type.startsWith("PIXIV_AT_BATCH_")) {
      throw new Error("Could not establish connection.");
    }
    return { ok: true };
  };
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.equal(
    fields["#status"].textContent,
    "Reload this extension at chrome://extensions, then refresh this tab."
  );
  assert.equal(fields["#translateAll"].disabled, true);

  // An old listener that returns nothing at all resolves undefined instead.
  chrome.tabs.sendMessage = async (_id, message) => {
    sent.push(message);
    return message.type.startsWith("PIXIV_AT_BATCH_") ? undefined : { ok: true };
  };
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.equal(
    fields["#status"].textContent,
    "Reload this extension at chrome://extensions, then refresh this tab."
  );
  chrome.tabs.sendMessage = workingSendMessage;

  // A multi-page work names its page count on the button.
  tabs = [{ id: 7, url: "https://www.pixiv.net/en/artworks/137104895" }];
  batchReply = { ok: true, state: idleBatch, work: { ok: true, total: 24, currentPage: 0 } };
  sent = [];
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.ok(
    sent.some((message) => message.type === "PIXIV_AT_BATCH_START"),
    "clicking an idle button starts a run"
  );
  assert.equal(fields["#translateAll"].textContent, "Translate all 24 pages");
  assert.equal(fields["#translateAll"].disabled, false);

  // While a run is active the same button stops it and shows progress.
  batchReply = {
    ok: true,
    state: { ...idleBatch, active: true, workId: "137104895", total: 24, done: 4, settled: 4 },
    work: { ok: true, total: 24, currentPage: 0 },
  };
  sent = [];
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.equal(fields["#translateAll"].textContent, "Stop (4 / 24)");
  assert.equal(fields["#translateAll"].dataset.running, "true");

  sent = [];
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.ok(
    sent.some((message) => message.type === "PIXIV_AT_BATCH_STOP"),
    "clicking a running button stops the run"
  );

  // Once the run ends the button returns to its start label.
  batchReply = { ok: true, state: idleBatch, work: { ok: true, total: 24, currentPage: 0 } };
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.equal(fields["#translateAll"].dataset.running, undefined);
  assert.equal(fields["#translateAll"].textContent, "Translate all 24 pages");

  // A single-page work is refused, and the reason reaches the status line.
  batchReply = { ok: true, state: idleBatch, work: { ok: true, total: 1, currentPage: 0 } };
  startReply = { ok: false, reason: "single-page" };
  fields["#translateAll"].dispatch("click");
  await settle();
  assert.equal(fields["#status"].textContent, "This work has a single page.");
  assert.equal(fields["#translateAll"].disabled, true);

  fields["#exportPage"].dispatch("click");
  await settle();
  assert.deepEqual(exported[0], { type: "PIXIV_AT_EXPORT", kind: "page", workId: "137104895", pageIndex: 2, expectedPages: 24 });
  assert.match(fields["#exportStatus"].textContent, /Download started.*missing.*LocalSend/);
  assert.equal(fields["#exportPage"].disabled, false);
  fields["#exportWork"].dispatch("click");
  await settle();
  assert.equal(exported[1].kind, "work");
  exportContext = { ...exportContext, pageIndex: null };
  fields["#exportPage"].dispatch("click");
  await settle();
  assert.match(fields["#exportStatus"].textContent, /Scroll to the artwork/);
  assert.equal(exported.length, 2);
  exportReply = { ok: false, error: "No saved PNG is available." };
  fields["#exportWork"].dispatch("click");
  await settle();
  assert.equal(fields["#exportStatus"].textContent, "No saved PNG is available.");
  tabs = [];
  fields["#exportWork"].dispatch("click");
  await settle();
  assert.match(fields["#exportStatus"].textContent, /Open a Pixiv/);

  tabs = [{ id: 7, url: "https://www.pixiv.net/en/artworks/137104895" }];
  exportContext = { ok: true, workId: "137104895", pageIndex: 2, expectedPages: 24,
    originalUrls: Array.from({ length: 24 }, (_, page) => `https://i.pximg.net/img-original/img/2026/01/01/00/00/00/137104895_p${page}.jpg`) };
  fields["#downloadOriginals"].dispatch("click");
  await settle();
  assert.equal(originalDownloads.length, 1);
  assert.equal(originalDownloads[0].workId, "137104895");
  assert.equal(originalDownloads[0].expectedPages, 24);
  assert.deepEqual(originalDownloads[0].originalUrls, exportContext.originalUrls);
  assert.match(fields["#exportStatus"].textContent, /Downloaded 24 original image/);

  console.log(
    "popup-settings: single-mode, prefetch, version, and batch button cases passed"
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
