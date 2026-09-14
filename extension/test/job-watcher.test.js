const assert = require("node:assert/strict");

require("../job-watcher.js");

function response(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return payload;
    },
  };
}

function job(id = "job") {
  return {
    protocol_version: 3,
    status_url: `/v1/jobs/${id}`,
    rendered_url: `/v1/jobs/${id}/rendered`,
  };
}

function snapshot(stage, revision, extra = {}) {
  return {
    protocol_version: 3,
    id: "job",
    stage,
    message: stage,
    progress: stage === "completed" ? 1 : 0.9,
    revision,
    updated_at: new Date().toISOString(),
    ...extra,
  };
}

function delay(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function immediateCacheCompletion() {
  const completed = [];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: job("cached"),
    fetchImpl: async () =>
      response(snapshot("completed", 2, { result: { cache_hit: true } })),
    onCompleted: (result) => completed.push(result),
    pollIntervalMs: 1,
  });
  await delay(5);
  assert.deepEqual(completed, [{ cache_hit: true }]);
}

async function progressesFromNinetyPercentToCompleted() {
  const progress = [];
  const completed = [];
  const replies = [
    snapshot("detecting", 2, { message: "Using cached result", progress: 0.9 }),
    snapshot("completed", 3, { result: { id: "done" } }),
  ];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: job("progress"),
    fetchImpl: async () => response(replies.shift()),
    onProgress: (value) => progress.push(value.progress),
    onCompleted: (result) => completed.push(result),
    pollIntervalMs: 1,
  });
  await delay(10);
  assert.deepEqual(progress, [0.9]);
  assert.deepEqual(completed, [{ id: "done" }]);
}

async function abortsHungRequestsAndReportsBackendUnreachable() {
  let aborts = 0;
  const failures = [];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: job("hung"),
    fetchImpl: async (_url, options) => {
      options.signal.addEventListener("abort", () => {
        aborts += 1;
      });
      return new Promise(() => {});
    },
    onFailed: (message) => failures.push(message),
    requestTimeoutMs: 2,
    pollIntervalMs: 1,
    maxConsecutiveFailures: 5,
  });
  await delay(150);
  assert.equal(aborts, 5);
  assert.equal(failures.length, 1);
  assert.match(failures[0], /five attempts/);
}

async function recoversAfterTransientFailures() {
  let calls = 0;
  const completed = [];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: job("transient"),
    fetchImpl: async () => {
      calls += 1;
      if (calls < 3) throw new Error("temporary");
      return response(snapshot("completed", 4, { result: { recovered: true } }));
    },
    onCompleted: (result) => completed.push(result),
    pollIntervalMs: 1,
  });
  await delay(60);
  assert.equal(calls, 3);
  assert.deepEqual(completed, [{ recovered: true }]);
}

async function rejectsProtocolMismatch() {
  let fetchCalls = 0;
  const failures = [];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: { ...job("old"), protocol_version: 1 },
    fetchImpl: async () => {
      fetchCalls += 1;
      return response(snapshot("completed", 1));
    },
    onFailed: (message) => failures.push(message),
  });
  await delay(3);
  assert.equal(fetchCalls, 0);
  assert.match(failures[0], /restart the backend.*reload extension.*refresh/i);
}

async function rejectsSnapshotProtocolMismatch() {
  const failures = [];
  globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: job("old-snapshot"),
    fetchImpl: async () =>
      response({ ...snapshot("completed", 2), protocol_version: 1 }),
    onFailed: (message) => failures.push(message),
  });
  await delay(3);
  assert.match(failures[0], /protocol mismatch/i);
}

async function cancellationSuppressesStaleCompletion() {
  let resolveFetch;
  const completed = [];
  const watcher = globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: job("stale"),
    fetchImpl: () =>
      new Promise((resolve) => {
        resolveFetch = resolve;
      }),
    onCompleted: (result) => completed.push(result),
    pollIntervalMs: 1,
  });
  await delay(1);
  watcher.cancel();
  resolveFetch(response(snapshot("completed", 2, { result: { stale: true } })));
  await delay(3);
  assert.deepEqual(completed, []);
}

async function cancellationReleasesTheQueuedBackendJob() {
  const requests = [];
  const watcher = globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000/",
    job: { ...job("queued"), cancel_url: "/v1/jobs/queued/cancel" },
    fetchImpl: (url, options = {}) => {
      requests.push(`${options.method || "GET"} ${url}`);
      if (options.method === "POST") return Promise.resolve(response({ cancelled: true }));
      return new Promise((_resolve, reject) => {
        options.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      });
    },
    pollIntervalMs: 1,
  });
  await delay(1);
  watcher.cancel();
  watcher.cancel();
  await delay(3);
  assert.deepEqual(
    requests.filter((request) => request.startsWith("POST")),
    ["POST http://127.0.0.1:8000/v1/jobs/queued/cancel"]
  );
}

async function finishedJobIsNotCancelledOnTheBackend() {
  const methods = [];
  const watcher = globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: "http://127.0.0.1:8000",
    job: { ...job("done"), cancel_url: "/v1/jobs/done/cancel" },
    fetchImpl: async (_url, options = {}) => {
      methods.push(options.method || "GET");
      return response(snapshot("completed", 2, { result: { done: true } }));
    },
    pollIntervalMs: 1,
  });
  await delay(5);
  watcher.cancel();
  await delay(3);
  assert.deepEqual(methods, ["GET"]);
}

(async () => {
  await immediateCacheCompletion();
  await progressesFromNinetyPercentToCompleted();
  await abortsHungRequestsAndReportsBackendUnreachable();
  await recoversAfterTransientFailures();
  await rejectsProtocolMismatch();
  await rejectsSnapshotProtocolMismatch();
  await cancellationSuppressesStaleCompletion();
  await cancellationReleasesTheQueuedBackendJob();
  await finishedJobIsNotCancelledOnTheBackend();
  console.log("job-watcher: 9 cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
