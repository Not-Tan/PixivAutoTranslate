const assert = require("node:assert/strict");

require("../job-watcher.js");

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.listeners = new Map();
    this.closed = false;
    this.onerror = null;
  }

  addEventListener(name, listener) {
    this.listeners.set(name, listener);
  }

  emit(name, payload) {
    this.listeners.get(name)?.({ data: JSON.stringify(payload) });
  }

  close() {
    this.closed = true;
  }
}

function response(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return payload;
    },
  };
}

function delay(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function pollsToCompletionAfterEventStreamFailure() {
  const source = new FakeEventSource();
  const completed = [];
  const watcher = globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: {
      events_url: "/v1/jobs/one/events",
      status_url: "/v1/jobs/one",
    },
    eventSourceFactory: (url) => {
      source.url = url;
      return source;
    },
    fetchImpl: async () => response({ stage: "completed", result: { id: "result" } }),
    onCompleted: (result) => completed.push(result),
    stallTimeoutMs: 100,
    pollIntervalMs: 1,
  });

  source.onerror();
  await delay(5);

  assert.deepEqual(completed, [{ id: "result" }]);
  assert.equal(source.closed, true);
  watcher.cancel();
}

async function completesDirectlyFromTheEventStream() {
  const source = new FakeEventSource();
  const completed = [];
  let fetchCalls = 0;
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: {
      events_url: "/v1/jobs/direct/events",
      status_url: "/v1/jobs/direct",
    },
    eventSourceFactory: () => source,
    fetchImpl: async () => {
      fetchCalls += 1;
      return response({ stage: "completed", result: { id: "polled" } });
    },
    onCompleted: (result) => completed.push(result),
    stallTimeoutMs: 100,
    pollIntervalMs: 1,
  });

  source.emit("completed", { payload: { result: { id: "streamed" } } });
  await delay(2);

  assert.deepEqual(completed, [{ id: "streamed" }]);
  assert.equal(fetchCalls, 0);
  assert.equal(source.closed, true);
}

async function pollingReportsAnExpiredJob() {
  const source = new FakeEventSource();
  const failures = [];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: {
      events_url: "/v1/jobs/two/events",
      status_url: "/v1/jobs/two",
    },
    eventSourceFactory: () => source,
    fetchImpl: async () => response(null, 404),
    onFailed: (message) => failures.push(message),
    stallTimeoutMs: 100,
    pollIntervalMs: 1,
  });

  source.onerror();
  await delay(5);

  assert.equal(failures.length, 1);
  assert.match(failures[0], /backend restarted/);
  assert.equal(source.closed, true);
}

async function cancellationIgnoresAnOldTerminalEvent() {
  const source = new FakeEventSource();
  const completed = [];
  const watcher = globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: {
      events_url: "/v1/jobs/three/events",
      status_url: "/v1/jobs/three",
    },
    eventSourceFactory: () => source,
    fetchImpl: async () => response({ stage: "detecting" }),
    onCompleted: (result) => completed.push(result),
    stallTimeoutMs: 100,
    pollIntervalMs: 1,
  });

  watcher.cancel();
  source.emit("completed", { payload: { result: { id: "stale" } } });

  assert.deepEqual(completed, []);
  assert.equal(source.closed, true);
}

(async () => {
  await pollsToCompletionAfterEventStreamFailure();
  await completesDirectlyFromTheEventStream();
  await pollingReportsAnExpiredJob();
  await cancellationIgnoresAnOldTerminalEvent();
  console.log("job-watcher: 4 cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
