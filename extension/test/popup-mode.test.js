const assert = require("node:assert/strict");

require("../translation-mode.js");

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
  "#translationMode": new FakeField(),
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
global.chrome = {
  runtime: {
    getManifest: () => ({ version: "0.3.0" }),
  },
  tabs: {
    query: async () => [],
    sendMessage: async () => ({ ok: true }),
  },
  storage: {
    local: {
      get: async () => ({
        backendUrl: "http://127.0.0.1:8000",
        autoTranslate: true,
        showTranslations: true,
        translationMode: "quality",
      }),
      set: async (settings) => {
        persisted = settings;
      },
    },
  },
};

require("../popup.js");

(async () => {
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(fields["#translationMode"].value, "quality");
  assert.match(fields["#version"].textContent, /0\.3\.0.*protocol 2/);

  fields["#translationMode"].value = "fast";
  fields["#translationMode"].dispatch("change");
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(persisted.translationMode, "fast");
  assert.equal(fields["#status"].textContent, "Saved");
  console.log("popup-mode: persistence and version cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
