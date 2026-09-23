(() => {
  const KEEPALIVE_POLL_MS = 20_000;
  // Every page of a work shares one path; only the _pN_ page number changes.
  // Master images are always the size Pixiv displays, so a prefetched page
  // has the same bytes, and the same cache entry, as the one shown later.
  const MASTER_PAGE = /^\/img-master\/img\/(?:\d+\/){6}(\d+)_p(\d+)(_master\d+\.\w+)$/;

  function workIdFromRoute(locationLike = location) {
    return /\/artworks\/(\d+)/.exec(locationLike.pathname)?.[1] ?? null;
  }

  function pageOf(imageUrl, workId) {
    let url;
    try {
      url = new URL(imageUrl);
    } catch {
      return null;
    }
    if (url.hostname !== "i.pximg.net") return null;
    const match = MASTER_PAGE.exec(url.pathname);
    return match && match[1] === workId ? Number(match[2]) : null;
  }

  // Rewrites a page URL to another page of the same work. The size variant is
  // preserved, so the rewritten page has the bytes, and the cache entry, the
  // reader loads later.
  function pageUrlFor(imageUrl, workId, pageNumber) {
    const page = pageOf(imageUrl, workId);
    if (page === null || !Number.isInteger(pageNumber) || pageNumber < 0) {
      return null;
    }
    const target = new URL(imageUrl);
    target.pathname = target.pathname.replace(
      `/${workId}_p${page}_`,
      `/${workId}_p${pageNumber}_`
    );
    return target.href;
  }

  function nextPageUrls(imageUrl, workId, count) {
    const page = pageOf(imageUrl, workId);
    if (page === null) return [];
    return Array.from({ length: count }, (_, offset) =>
      pageUrlFor(imageUrl, workId, page + offset + 1)
    );
  }

  // submit(url) resolves to the service worker's reply ({ ok, job } or
  // { ok: false, status }); watch(job, pollIntervalMs) returns a job watcher.
  function createPrefetcher({ submit, watch }) {
    let workId = null;
    let lastPage = Infinity;
    // Page URL -> its job watcher, or null while the page is being submitted.
    const requested = new Map();

    function followWork(nextWorkId) {
      if (nextWorkId === workId) return;
      // Cancelling drops pages of the previous work from the backend queue.
      for (const watcher of requested.values()) watcher?.cancel();
      requested.clear();
      workId = nextWorkId;
      lastPage = Infinity;
    }

    async function request(url) {
      const work = workId;
      let reply = null;
      try {
        reply = await submit(url);
      } catch (_error) {
        // Failed pages are not retried; the page is still translated on arrival.
      }
      if (!reply?.ok) {
        if (reply?.status === 404 && work === workId) {
          lastPage = Math.min(lastPage, pageOf(url, work) - 1);
        }
        return;
      }
      const watcher = watch(reply.job, KEEPALIVE_POLL_MS);
      if (work !== workId || !requested.has(url)) {
        watcher.cancel();
        return;
      }
      requested.set(url, watcher);
    }

    return Object.freeze({
      followWork,
      // Requests the pages after the furthest page on screen, once each.
      update({ workId: currentWork, visibleUrls, pagesAhead }) {
        followWork(currentWork);
        if (!workId || pagesAhead <= 0) return;
        const pages = visibleUrls
          .map((url) => ({ url, page: pageOf(url, workId) }))
          .filter(({ page }) => page !== null);
        if (!pages.length) return;
        const furthest = pages.reduce((best, item) => (item.page > best.page ? item : best));
        for (const url of nextPageUrls(furthest.url, workId, pagesAhead)) {
          if (requested.has(url) || pageOf(url, workId) > lastPage) continue;
          requested.set(url, null);
          void request(url);
        }
      },
      cancelAll() {
        followWork(null);
      },
    });
  }

  globalThis.PixivAutoTranslatePrefetch = Object.freeze({
    createPrefetcher,
    nextPageUrls,
    pageOf,
    pageUrlFor,
    workIdFromRoute,
  });
})();
