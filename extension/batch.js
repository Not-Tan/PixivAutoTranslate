(() => {
  // The window only refills when a poll observes a terminal stage, so this also
  // bounds how long a finished page holds its slot. The prefetcher can afford 20
  // seconds because it never waits on its pages; a batch of cached pages that
  // each complete in milliseconds would crawl. Three watchers at this interval
  // are ~2 requests per second to loopback, and still two orders of magnitude
  // inside the backend's 180-second abandonment sweep.
  const POLL_INTERVAL_MS = 1_500;
  // Every outstanding job pins a copy of the image in backend memory and costs a
  // CDN fetch, so only a few wait ahead of the single processing slot. More than
  // one keeps the next image already downloaded when the current page finishes.
  const MAX_IN_FLIGHT = 3;
  // A backend that stopped accepting pages should end the run, not fail each of
  // a hundred pages in turn.
  const MAX_SUBMIT_FAILURES = 2;
  // Guards against a nonsense page count; no real work approaches this.
  const MAX_BATCH_PAGES = 200;

  const { pageOf, pageUrlFor } = globalThis.PixivAutoTranslatePrefetch;

  // Pages nearest the reader first, then wrapping round to the start of the work.
  function pageOrder(currentPage, total) {
    if (!Number.isInteger(total) || total <= 0) return [];
    const start =
      Number.isInteger(currentPage) && currentPage >= 0 ? currentPage % total : 0;
    return Array.from({ length: total }, (_, offset) => (start + offset) % total);
  }

  // Without a page count the run scans forward until the image CDN reports the
  // end of the work, then sweeps the earlier pages the reader has already passed.
  function createPageSource(currentPage, total) {
    if (Number.isInteger(total) && total > 0) {
      // Slicing rather than capping the total keeps every page number correct.
      const order = pageOrder(currentPage, total).slice(0, MAX_BATCH_PAGES);
      let index = 0;
      return {
        next: () => (index < order.length ? order[index++] : null),
        end: () => {
          index = order.length;
        },
      };
    }
    const start =
      Number.isInteger(currentPage) && currentPage >= 0 ? currentPage : 0;
    let forward = start;
    let backlog = 0;
    let issued = 0;
    let scanning = true;
    return {
      next() {
        if (issued >= MAX_BATCH_PAGES) return null;
        const page = scanning
          ? forward++
          : backlog < start
            ? backlog++
            : null;
        if (page !== null) issued += 1;
        return page;
      },
      end() {
        if (scanning) scanning = false;
        else backlog = start;
      },
    };
  }

  // submit(url) resolves to the service worker's reply ({ ok, job } or
  // { ok: false, status, error }); watch(job, pollIntervalMs, callbacks) returns
  // a job watcher; fetchPageCount(workId) resolves to the work's page count or
  // null; onChange(state) reports progress.
  function createBatchTranslator({
    submit,
    watch,
    fetchPageCount,
    onChange = () => {},
  }) {
    // Work id -> page count, or null once it is known to be undiscoverable.
    const pageCounts = new Map();
    let run = null;

    function snapshot() {
      if (!run) {
        return Object.freeze({
          active: false,
          workId: null,
          total: null,
          done: 0,
          failed: 0,
          settled: 0,
          indeterminate: false,
          outcome: null,
          error: null,
        });
      }
      return Object.freeze({
        active: run.active,
        workId: run.workId,
        total: run.total,
        done: run.done,
        failed: run.failed,
        settled: run.done + run.failed,
        indeterminate: run.total === null,
        outcome: run.outcome,
        error: run.error,
      });
    }

    function publish() {
      onChange(snapshot());
    }

    async function resolveTotal(workId) {
      if (pageCounts.has(workId)) return pageCounts.get(workId);
      let total = null;
      try {
        const value = await fetchPageCount(workId);
        if (Number.isInteger(value) && value > 0) total = value;
      } catch (_error) {
        // An undiscoverable count only costs the progress bar its total; the
        // run still ends correctly on a 404 from the image CDN.
      }
      pageCounts.set(workId, total);
      return total;
    }

    function stop(outcome = "stopped") {
      if (!run || !run.active) return;
      run.active = false;
      run.outcome = outcome;
      // Cancelling drops pages still queued in the backend. A page that is
      // already processing finishes on purpose, so its result reaches the cache.
      for (const watcher of run.inFlight.values()) watcher?.cancel();
      run.inFlight.clear();
      publish();
    }

    function settle(owner, url, translated) {
      if (run !== owner || !owner.active || !owner.inFlight.has(url)) return;
      owner.inFlight.delete(url);
      if (translated) owner.done += 1;
      else owner.failed += 1;
      publish();
      pump();
    }

    async function request(owner, url) {
      let reply = null;
      try {
        reply = await submit(url);
      } catch (_error) {
        // Treated as a submission failure below.
      }
      const stale = run !== owner || !owner.active;

      if (!reply?.ok) {
        if (stale) return;
        owner.inFlight.delete(url);
        if (reply?.status === 404) {
          // Past the last page of the work.
          owner.source.end();
          owner.submitFailures = 0;
        } else {
          owner.failed += 1;
          owner.submitFailures += 1;
          if (owner.submitFailures >= MAX_SUBMIT_FAILURES) {
            owner.error =
              reply?.error || "The backend stopped accepting pages.";
            stop("error");
            return;
          }
        }
        publish();
        pump();
        return;
      }

      // The reply can arrive after the run ended, and that job still has to be
      // dropped from the backend queue rather than left for the abandonment sweep.
      const watcher = watch(reply.job, POLL_INTERVAL_MS, {
        onCompleted: () => settle(owner, url, true),
        onFailed: () => settle(owner, url, false),
      });
      if (stale || !owner.inFlight.has(url)) {
        watcher.cancel();
        return;
      }
      owner.submitFailures = 0;
      owner.inFlight.set(url, watcher);
    }

    function pump() {
      if (!run || !run.active) return;
      const owner = run;
      while (owner.inFlight.size < MAX_IN_FLIGHT) {
        const page = owner.source.next();
        if (page === null) break;
        const url = pageUrlFor(owner.templateUrl, owner.workId, page);
        if (url === null) break;
        if (owner.seen.has(url)) continue;
        owner.seen.add(url);
        // The placeholder reserves the slot while the image is being fetched.
        owner.inFlight.set(url, null);
        void request(owner, url);
      }
      if (owner.inFlight.size === 0) {
        owner.active = false;
        owner.outcome = "finished";
        publish();
      }
    }

    return Object.freeze({
      // Resolves the work's page count without starting a run, so the popup can
      // label and enable its button.
      async inspect({ workId, templateUrl }) {
        if (!workId || !templateUrl) return { ok: false, reason: "no-work" };
        const currentPage = pageOf(templateUrl, workId);
        if (currentPage === null) {
          return { ok: false, reason: "unsupported-image" };
        }
        return { ok: true, total: await resolveTotal(workId), currentPage };
      },

      async start({ workId, templateUrl }) {
        if (!workId || !templateUrl) return { ok: false, reason: "no-work" };
        const currentPage = pageOf(templateUrl, workId);
        if (currentPage === null) {
          return { ok: false, reason: "unsupported-image" };
        }
        if (run?.active && run.workId === workId) {
          return { ok: true, started: false, total: run.total };
        }
        stop("cancelled");
        const total = await resolveTotal(workId);
        if (total === 1) return { ok: false, reason: "single-page" };
        run = {
          active: true,
          workId,
          templateUrl,
          total,
          source: createPageSource(currentPage, total),
          inFlight: new Map(),
          seen: new Set(),
          done: 0,
          failed: 0,
          submitFailures: 0,
          outcome: null,
          error: null,
        };
        publish();
        pump();
        return { ok: true, started: true, total };
      },

      stop() {
        stop("stopped");
      },

      // Page flips within a work keep the run; leaving the work ends it.
      followWork(nextWorkId) {
        if (!run || run.workId === nextWorkId) return;
        stop("cancelled");
        run = null;
        publish();
      },

      isActive() {
        return Boolean(run?.active);
      },

      state: snapshot,
    });
  }

  globalThis.PixivAutoTranslateBatch = Object.freeze({
    MAX_BATCH_PAGES,
    MAX_IN_FLIGHT,
    POLL_INTERVAL_MS,
    createBatchTranslator,
    createPageSource,
    pageOrder,
  });
})();
