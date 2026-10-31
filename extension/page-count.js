(() => {
  const AJAX_TIMEOUT_MS = 4_000;

  // Pixiv embeds the work it served the document for. After a client-side
  // navigation the tag still describes the *previous* work, so it is only
  // trustworthy when it still names the work being read.
  function pageCountFromPreload(workId, doc) {
    const content = doc?.querySelector?.("meta#meta-preload-data")?.content;
    if (!content || !workId) return null;
    let pageCount;
    try {
      pageCount = JSON.parse(content)?.illust?.[workId]?.pageCount;
    } catch (_error) {
      return null;
    }
    return Number.isInteger(pageCount) && pageCount > 0 ? pageCount : null;
  }

  async function fetchArtworkPagesFromApi(
    workId,
    { fetchImpl = (...args) => fetch(...args), timeoutMs = AJAX_TIMEOUT_MS } = {}
  ) {
    if (!workId) return null;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(
        `https://www.pixiv.net/ajax/illust/${encodeURIComponent(workId)}/pages?lang=en`,
        {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        }
      );
      if (!response?.ok) return null;
      const payload = await response.json();
      // A gated or deleted work answers with error:true and a null body.
      if (payload?.error || !Array.isArray(payload?.body)) return null;
      return payload.body;
    } catch (_error) {
      // A missing count only costs the progress bar its total.
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  async function fetchPageCountFromApi(workId, options = {}) {
    const pages = await fetchArtworkPagesFromApi(workId, options);
    return pages?.length || null;
  }

  // The free source first, the network only when it cannot answer.
  async function resolvePageCount(workId, options = {}) {
    const { doc = globalThis.document, ...rest } = options;
    return (
      pageCountFromPreload(workId, doc) ??
      (await fetchPageCountFromApi(workId, rest))
    );
  }

  globalThis.PixivAutoTranslatePages = Object.freeze({
    fetchArtworkPagesFromApi,
    fetchPageCountFromApi,
    pageCountFromPreload,
    resolvePageCount,
  });
})();
