const assert = require("node:assert/strict");

require("../raster-loader.js");

async function missingPngUsesDomFallback() {
  let fetchCalls = 0;
  const display = await globalThis.PixivAutoTranslateRaster.resolveDisplay(
    { rendered_image_available: false, regions: [{ id: "one" }] },
    null,
    { fetchImpl: async () => { fetchCalls += 1; } }
  );
  assert.equal(display.mode, "dom");
  assert.equal(fetchCalls, 0);
  assert.match(display.warning, /showing text overlays/);
}

async function failedPngUsesDomFallback() {
  const display = await globalThis.PixivAutoTranslateRaster.resolveDisplay(
    { rendered_image_available: true, regions: [] },
    "http://127.0.0.1:8000/v1/jobs/one/rendered",
    {
      fetchImpl: async () => ({ ok: false, status: 409 }),
      timeoutMs: 20,
    }
  );
  assert.equal(display.mode, "dom");
  assert.match(display.error.message, /409/);
}

async function decodeTimeoutAbortsAndRevokes() {
  let aborted = false;
  const revoked = [];
  const display = await globalThis.PixivAutoTranslateRaster.resolveDisplay(
    { rendered_image_available: true, regions: [] },
    "http://127.0.0.1:8000/v1/jobs/two/rendered",
    {
      fetchImpl: async (_url, options) => {
        options.signal.addEventListener("abort", () => { aborted = true; });
        return { ok: true, status: 200, async blob() { return {}; } };
      },
      imageFactory: () => ({ decode: () => new Promise(() => {}) }),
      createObjectURL: () => "blob:test",
      revokeObjectURL: (url) => revoked.push(url),
      timeoutMs: 2,
    }
  );
  assert.equal(display.mode, "dom");
  assert.equal(aborted, true);
  assert.deepEqual(revoked, ["blob:test"]);
}

(async () => {
  await missingPngUsesDomFallback();
  await failedPngUsesDomFallback();
  await decodeTimeoutAbortsAndRevokes();
  console.log("raster-loader: 3 cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
