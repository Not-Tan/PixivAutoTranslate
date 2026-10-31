const assert = require("node:assert/strict");

require("../page-count.js");

const { fetchArtworkPagesFromApi, fetchPageCountFromApi, pageCountFromPreload, resolvePageCount } =
  globalThis.PixivAutoTranslatePages;

const WORK = "137104895";

function preloadDoc(payload) {
  const content = typeof payload === "string" ? payload : JSON.stringify(payload);
  return {
    querySelector: (selector) =>
      selector === "meta#meta-preload-data" ? { content } : null,
  };
}

function jsonResponse(payload, ok = true) {
  return { ok, json: async () => payload };
}

function preloadCases() {
  assert.equal(
    pageCountFromPreload(WORK, preloadDoc({ illust: { [WORK]: { pageCount: 24 } } })),
    24
  );

  // The tag describes the work the document was served for, so after a
  // client-side navigation it names a different work and must be ignored.
  assert.equal(
    pageCountFromPreload(WORK, preloadDoc({ illust: { 999: { pageCount: 24 } } })),
    null,
    "a stale preload tag must not be trusted"
  );

  assert.equal(pageCountFromPreload(WORK, preloadDoc("not json{")), null);
  assert.equal(pageCountFromPreload(WORK, preloadDoc({ illust: {} })), null);
  assert.equal(
    pageCountFromPreload(WORK, preloadDoc({ illust: { [WORK]: { pageCount: 0 } } })),
    null
  );
  assert.equal(pageCountFromPreload(WORK, { querySelector: () => null }), null);
  assert.equal(pageCountFromPreload(WORK, undefined), null);
  assert.equal(pageCountFromPreload(null, preloadDoc({ illust: {} })), null);
}

async function apiCases() {
  let requested = null;
  const count = await fetchPageCountFromApi(WORK, {
    fetchImpl: async (url, init) => {
      requested = { url, init };
      return jsonResponse({ error: false, body: [{}, {}, {}] });
    },
  });
  assert.equal(count, 3);
  assert.match(requested.url, /\/ajax\/illust\/137104895\/pages/);
  assert.equal(requested.init.credentials, "same-origin");

  const original = `https://i.pximg.net/img-original/img/2026/01/01/00/00/00/${WORK}_p0.png`;
  assert.deepEqual(await fetchArtworkPagesFromApi(WORK, {
    fetchImpl: async () => jsonResponse({ error: false, body: [{ urls: { original } }] }),
  }), [{ urls: { original } }]);

  // A gated or deleted work answers with error:true and no body.
  assert.equal(
    await fetchPageCountFromApi(WORK, {
      fetchImpl: async () => jsonResponse({ error: true, body: null }),
    }),
    null
  );
  assert.equal(
    await fetchPageCountFromApi(WORK, {
      fetchImpl: async () => jsonResponse({}, false),
    }),
    null
  );
  assert.equal(
    await fetchPageCountFromApi(WORK, {
      fetchImpl: async () => {
        throw new Error("offline");
      },
    }),
    null,
    "a network failure only costs the total"
  );
  assert.equal(await fetchPageCountFromApi(null, { fetchImpl: async () => {} }), null);
}

async function resolutionPrefersTheFreeSource() {
  let calls = 0;
  const fetchImpl = async () => {
    calls += 1;
    return jsonResponse({ body: [{}, {}] });
  };

  assert.equal(
    await resolvePageCount(WORK, {
      doc: preloadDoc({ illust: { [WORK]: { pageCount: 24 } } }),
      fetchImpl,
    }),
    24
  );
  assert.equal(calls, 0, "the preload tag must avoid the network call");

  assert.equal(
    await resolvePageCount(WORK, {
      doc: preloadDoc({ illust: { 999: { pageCount: 24 } } }),
      fetchImpl,
    }),
    2,
    "a stale preload tag falls through to the API"
  );
  assert.equal(calls, 1);
}

(async () => {
  preloadCases();
  await apiCases();
  await resolutionPrefersTheFreeSource();
  console.log("page-count: preload, stale-tag, API, and fallback cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
