const assert = require("node:assert/strict");

require("../translation-mode.js");

const mode = globalThis.PixivAutoTranslateMode;

assert.equal(mode.normalize(undefined), "fast");
assert.equal(mode.normalize("fast"), "fast");
assert.equal(mode.normalize("quality"), "quality");
assert.equal(mode.normalize("unsupported"), "fast");

const endpoint = new URL("http://127.0.0.1:8000/v1/jobs?source_url=image");
mode.applyToEndpoint(endpoint, "quality");
assert.equal(endpoint.searchParams.get("translation_mode"), "quality");
mode.applyToEndpoint(endpoint, "invalid");
assert.equal(endpoint.searchParams.get("translation_mode"), "fast");

assert.equal(mode.changed("fast", "quality"), true);
assert.equal(mode.changed("quality", "quality"), false);

console.log("translation-mode: 10 cases passed");
