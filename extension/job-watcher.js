(() => {
  const PROGRESS_STAGES = Object.freeze([
    "queued",
    "detecting",
    "recognizing",
    "translating",
    "inpainting",
  ]);
  const DEFAULT_STALL_TIMEOUT_MS = 8_000;
  const DEFAULT_POLL_INTERVAL_MS = 1_500;
  const DEFAULT_MAX_POLL_ERRORS = 5;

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
    stallTimeoutMs = DEFAULT_STALL_TIMEOUT_MS,
    pollIntervalMs = DEFAULT_POLL_INTERVAL_MS,
    maxPollErrors = DEFAULT_MAX_POLL_ERRORS,
    eventSourceFactory = (url) => new EventSource(url),
    fetchImpl = (...args) => fetch(...args),
  }) {
    if (!job?.events_url || !job?.status_url) {
      throw new Error("The backend did not provide job event and status URLs.");
    }

    const eventsUrl = endpoint(backendUrl, job.events_url);
    const statusUrl = endpoint(backendUrl, job.status_url);
    let source = null;
    let terminal = false;
    let polling = false;
    let pollErrors = 0;
    let pollTimer = null;
    let stallTimer = null;

    function clearTimer(timer) {
      if (timer !== null) clearTimeout(timer);
    }

    function cleanup() {
      clearTimer(pollTimer);
      clearTimer(stallTimer);
      pollTimer = null;
      stallTimer = null;
      source?.close();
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

    function schedulePoll() {
      if (terminal) return;
      clearTimer(pollTimer);
      pollTimer = setTimeout(pollOnce, pollIntervalMs);
    }

    async function pollOnce() {
      if (terminal) return;
      try {
        const response = await fetchImpl(statusUrl, { cache: "no-store" });
        if (terminal) return;
        if (response.status === 404) {
          fail("Translation job expired after the backend restarted. Try translating again.");
          return;
        }
        if (!response.ok) {
          throw new Error(`Job status request failed (${response.status}).`);
        }

        const snapshot = await response.json();
        if (terminal) return;
        pollErrors = 0;
        if (snapshot.stage === "completed") {
          if (snapshot.result) {
            complete(snapshot.result);
          } else {
            fail("The backend completed the job without returning a result.");
          }
          return;
        }
        if (snapshot.stage === "failed") {
          fail(snapshot.error || "Translation failed.");
          return;
        }
        schedulePoll();
      } catch (_error) {
        if (terminal) return;
        pollErrors += 1;
        if (pollErrors >= maxPollErrors) {
          fail("Lost connection to the local backend. Check that it is still running.");
          return;
        }
        schedulePoll();
      }
    }

    function startPolling() {
      if (terminal || polling) return;
      polling = true;
      clearTimer(stallTimer);
      stallTimer = null;
      void pollOnce();
    }

    function armStallTimer() {
      if (terminal || polling) return;
      clearTimer(stallTimer);
      stallTimer = setTimeout(startPolling, stallTimeoutMs);
    }

    function parseEvent(message) {
      return JSON.parse(message.data);
    }

    function handleProgress(message) {
      if (terminal) return;
      try {
        const event = parseEvent(message);
        armStallTimer();
        onProgress(event);
      } catch (_error) {
        startPolling();
      }
    }

    try {
      source = eventSourceFactory(eventsUrl);
      for (const stage of PROGRESS_STAGES) {
        source.addEventListener(stage, handleProgress);
      }
      source.addEventListener("completed", (message) => {
        try {
          const event = parseEvent(message);
          if (event.payload?.result) {
            complete(event.payload.result);
          } else {
            startPolling();
          }
        } catch (_error) {
          startPolling();
        }
      });
      source.addEventListener("failed", (message) => {
        try {
          const event = parseEvent(message);
          fail(event.message || "Translation failed.");
        } catch (_error) {
          fail("Translation failed.");
        }
      });
      source.onerror = startPolling;
      armStallTimer();
    } catch (_error) {
      startPolling();
    }

    return Object.freeze({
      cancel() {
        if (terminal) return;
        terminal = true;
        cleanup();
      },
    });
  }

  globalThis.PixivAutoTranslateJobs = Object.freeze({ createJobWatcher });
})();
