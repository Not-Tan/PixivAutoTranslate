const assert = require("node:assert/strict");

class FakeField {
  constructor() {
    this.value = "";
    this.checked = false;
    this.textContent = "";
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
};

global.document = {
  querySelector(selector) {
    return fields[selector];
  },
};

let persisted = null;
let removed = null;
global.chrome = {
  runtime: {
    getManifest: () => ({ version: "0.4.1" }),
  },
  tabs: {
    query: async () => [],
    sendMessage: async () => ({ ok: true }),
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

require("../popup.js");

(async () => {
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(removed, "translationMode");
  assert.match(fields["#version"].textContent, /0\.4\.1.*protocol 3/);

  fields["#autoTranslate"].checked = false;
  fields["#autoTranslate"].dispatch("change");
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal("translationMode" in persisted, false);
  assert.equal(fields["#status"].textContent, "Saved");

  assert.equal(fields["#prefetchPages"].value, "2");
  fields["#prefetchPages"].value = "1";
  fields["#prefetchPages"].dispatch("change");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(persisted.prefetchPages, 1);
  console.log("popup-settings: single-mode, prefetch, and version cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
