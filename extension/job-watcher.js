(() => {
  const PROTOCOL_VERSION = 3;
  const DEFAULT_POLL_INTERVAL_MS = 750;
  const DEFAULT_REQUEST_TIMEOUT_MS = 3_000;
  const DEFAULT_MAX_CONSECUTIVE_FAILURES = 5;
  const PROTOCOL_MISMATCH_MESSAGE =
    "Extension/backend protocol mismatch. Restart the backend, reload extension 0.6.0, and fully refresh this Pixiv tab.";

  function endpoint(backendUrl, path) {
    const backend = String(backendUrl || "").replace(/\/$/, "");
    return new URL(path, `${backend}/`).href;
  }

  function createJobWatcher({
    backendUrl,
    job,
    onProgress = () => {},
    onCompleted = () => {},
    onFailed = () => {},
    pollIntervalMs = DEFAULT_POLL_INTERVAL_MS,
    requestTimeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
    maxConsecutiveFailures = DEFAULT_MAX_CONSECUTIVE_FAILURES,
    fetchImpl = (...args) => fetch(...args),
    abortControllerFactory = () => new AbortController(),
  }) {
    if (!job?.status_url) {
      throw new Error("The backend did not provide a job status URL.");
    }

    const statusUrl = endpoint(backendUrl, job.status_url);
    let terminal = false;
    let pollTimer = null;
    let activeController = null;
    let consecutiveFailures = 0;
    let latestRevision = 0;

    function cleanup() {
      if (pollTimer !== null) clearTimeout(pollTimer);
      pollTimer = null;
      activeController?.abort();
      activeController = null;
    }

    function complete(result) {
      if (terminal) return;
      terminal = true;
      cleanup();
      onCompleted(result);
    }

    function fail(message) {
      if (terminal) return;
      terminal = true;
      cleanup();
      onFailed(message);
    }

    function hasMatchingProtocol(value) {
      return Number(value) === PROTOCOL_VERSION;
    }

    // Frees the backend queue when the page stops waiting. The backend ignores
    // this for work already in progress, so that result still reaches its cache.
    function requestBackendCancellation() {
      if (!job.cancel_url) return;
      try {
        Promise.resolve(
          fetchImpl(endpoint(backendUrl, job.cancel_url), {
            method: "POST",
            cache: "no-store",
          })
        ).catch(() => {});
      } catch (_error) {
        // Polling has already stopped; a missed cancellation only costs queue time.
      }
    }

    function schedulePoll() {
      if (terminal) return;
      pollTimer = setTimeout(() => void pollOnce(), pollIntervalMs);
    }

    async function fetchSnapshot() {
      const controller = abortControllerFactory();
      activeController = controller;
      let timeoutId;
      const timeout = new Promise((_, reject) => {
        timeoutId = setTimeout(() => {
          controller.abort();
          reject(new Error("Job status request timed out."));
        }, requestTimeoutMs);
      });
      const request = (async () => {
        const response = await fetchImpl(statusUrl, {
          cache: "no-store",
          signal: controller.signal,
        });
        if (response.status === 404) {
          const error = new Error(
            "Translation job expired after the backend restarted. Try translating again."
          );
          error.fatal = true;
          throw error;
        }
        if (!response.ok) {
          throw new Error(`Job status request failed (${response.status}).`);
        }
        return response.json();
      })();

      try {
        return await Promise.race([request, timeout]);
      } finally {
        clearTimeout(timeoutId);
        if (activeController === controller) activeController = null;
      }
    }

    async function pollOnce() {
      if (terminal) return;
      try {
        const snapshot = await fetchSnapshot();
        if (terminal) return;
        if (!hasMatchingProtocol(snapshot?.protocol_version)) {
          fail(PROTOCOL_MISMATCH_MESSAGE);
          return;
        }

        consecutiveFailures = 0;
        const revision = Number(snapshot.revision || 0);
        if (revision > latestRevision) {
          latestRevision = revision;
          if (snapshot.stage === "completed") {
            if (snapshot.result) complete(snapshot.result);
            else fail("The backend completed the job without returning a result.");
            return;
          }
          if (snapshot.stage === "failed") {
            fail(snapshot.error || snapshot.message || "Translation failed.");
            return;
          }
          onProgress(snapshot);
        }
        schedulePoll();
      } catch (error) {
        if (terminal) return;
        if (error?.fatal) {
          fail(error.message);
          return;
        }
        consecutiveFailures += 1;
        if (consecutiveFailures >= maxConsecutiveFailures) {
          fail(
            "Cannot reach the local backend after five attempts. Confirm it is running, then retry."
          );
          return;
        }
        schedulePoll();
      }
    }

    // Start in a microtask so callers can install the returned watcher as the owner first.
    Promise.resolve().then(() => {
      if (!hasMatchingProtocol(job.protocol_version)) {
        fail(PROTOCOL_MISMATCH_MESSAGE);
        return;
      }
      void pollOnce();
    });

    return Object.freeze({
      cancel() {
        if (terminal) return;
        terminal = true;
        cleanup();
        requestBackendCancellation();
      },
    });
  }

  globalThis.PixivAutoTranslateJobs = Object.freeze({
    PROTOCOL_VERSION,
    createJobWatcher,
  });
})();
