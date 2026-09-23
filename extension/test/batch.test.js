const assert = require("node:assert/strict");

require("../prefetch.js");
require("../batch.js");

const { createBatchTranslator, pageOrder, MAX_IN_FLIGHT, POLL_INTERVAL_MS } =
  globalThis.PixivAutoTranslateBatch;

const WORK = "137104895";
const page = (number, work = WORK) =>
  `https://i.pximg.net/img-master/img/2025/11/05/00/32/09/${work}_p${number}_master1200.jpg`;
const pageNumber = (url) => Number(/_p(\d+)_/.exec(url)[1]);
const settle = () => new Promise((resolve) => setImmediate(resolve));

// A harness whose jobs never finish on their own, so each test decides when a
// page completes and can therefore observe the submission window directly.
function harness({ total = 6, submit, lastPage = Infinity } = {}) {
  const submitted = [];
  const cancelled = [];
  const states = [];
  const pending = new Map();
  const translator = createBatchTranslator({
    submit:
      submit ||
      (async (url) => {
        submitted.push(url);
        return pageNumber(url) > lastPage
          ? { ok: false, status: 404, error: "Pixiv image fetch failed (404)." }
          : { ok: true, job: { id: url } };
      }),
    watch: (job, pollIntervalMs, callbacks) => {
      assert.equal(pollIntervalMs, POLL_INTERVAL_MS);
      pending.set(job.id, callbacks);
      return { cancel: () => cancelled.push(job.id) };
    },
    fetchPageCount: async () => total,
    onChange: (state) => states.push(state),
  });
  const finish = async (url, translated = true) => {
    const callbacks = pending.get(url);
    pending.delete(url);
    if (translated) callbacks.onCompleted({});
    else callbacks.onFailed("nope");
    await settle();
  };
  return { translator, submitted, cancelled, states, pending, finish };
}

function readingOrder() {
  assert.deepEqual(pageOrder(0, 4), [0, 1, 2, 3]);
  // Nearest the reader first, then wrapping back to the start of the work.
  assert.deepEqual(pageOrder(2, 5), [2, 3, 4, 0, 1]);
  assert.deepEqual(pageOrder(4, 5), [4, 0, 1, 2, 3]);
  assert.deepEqual(pageOrder(0, 0), []);
  assert.deepEqual(pageOrder(7, 3), [1, 2, 0]);
}

async function coversEveryPageExactlyOnceStartingAtTheReader() {
  const { translator, submitted, finish } = harness({ total: 6 });

  const started = await translator.start({ workId: WORK, templateUrl: page(2) });
  assert.deepEqual(started, { ok: true, started: true, total: 6 });
  await settle();

  // Drain the whole work one page at a time.
  const order = [];
  while (submitted.length > order.length) {
    const next = submitted[order.length];
    order.push(pageNumber(next));
    await finish(next);
  }

  assert.deepEqual(order, [2, 3, 4, 5, 0, 1]);
  assert.equal(translator.isActive(), false);
  assert.equal(translator.state().done, 6);
  assert.equal(translator.state().outcome, "finished");
}

async function neverExceedsTheSubmissionWindow() {
  const { translator, submitted, finish } = harness({ total: 20 });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();
  assert.equal(submitted.length, MAX_IN_FLIGHT, "window overrun at start");

  // Each completion refills exactly one slot.
  await finish(submitted[0]);
  assert.equal(submitted.length, MAX_IN_FLIGHT + 1);
  await finish(submitted[1]);
  assert.equal(submitted.length, MAX_IN_FLIGHT + 2);
}

async function reportsProgressAgainstTheKnownTotal() {
  const { translator, submitted, states, finish } = harness({ total: 4 });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();
  await finish(submitted[0]);

  const latest = states[states.length - 1];
  assert.equal(latest.total, 4);
  assert.equal(latest.settled, 1);
  assert.equal(latest.indeterminate, false);
  assert.equal(latest.active, true);
}

async function failedPagesAreCountedAndTheRunContinues() {
  const { translator, submitted, finish } = harness({ total: 3 });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();
  assert.equal(submitted.length, 3, "a three-page work fits the window exactly");
  await finish(submitted[0], false);
  await finish(submitted[1]);
  await finish(submitted[2]);

  const state = translator.state();
  assert.equal(state.failed, 1);
  assert.equal(state.done, 2);
  assert.equal(state.outcome, "finished");
}

async function scansToTheEndOfTheWorkWithoutAPageCount() {
  const { translator, submitted, finish } = harness({ total: null, lastPage: 4 });

  await translator.start({ workId: WORK, templateUrl: page(3) });
  await settle();
  assert.equal(translator.state().indeterminate, true);

  const visited = [];
  while (translator.isActive()) {
    const next = submitted.find(
      (url) => !visited.includes(pageNumber(url)) && pageNumber(url) <= 4
    );
    if (!next) break;
    visited.push(pageNumber(next));
    await finish(next);
  }

  // Pages 3 and 4 run forward; 5 and 6 are the 404 probes that end the scan;
  // 0 to 2 are known to exist because the reader was already past them.
  const requested = submitted.map(pageNumber).sort((a, b) => a - b);
  assert.deepEqual(new Set(requested.filter((n) => n <= 4)), new Set([0, 1, 2, 3, 4]));
  assert.ok(requested.some((n) => n > 4), "the end of the work is probed");
}

async function stoppingCancelsEveryOutstandingPage() {
  const { translator, submitted, cancelled } = harness({ total: 10 });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();
  translator.stop();

  assert.deepEqual(cancelled, submitted.slice(0, MAX_IN_FLIGHT));
  assert.equal(translator.isActive(), false);
  assert.equal(translator.state().outcome, "stopped");
}

async function leavingTheWorkCancelsAndClearsTheRun() {
  const { translator, submitted, cancelled, states } = harness({ total: 10 });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();

  translator.followWork(WORK);
  assert.deepEqual(cancelled, [], "a page flip within the work keeps its pages");

  translator.followWork("999");
  assert.deepEqual(cancelled, submitted.slice(0, MAX_IN_FLIGHT));
  assert.equal(states[states.length - 1].workId, null, "the chip state is cleared");
}

async function pageSubmittedAfterStoppingIsCancelledAtOnce() {
  let finishSubmit;
  const { translator, cancelled } = harness({
    total: 4,
    submit: () => new Promise((resolve) => (finishSubmit = resolve)),
  });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();
  translator.stop();
  finishSubmit({ ok: true, job: { id: "late" } });
  await settle();

  assert.deepEqual(cancelled, ["late"]);
}

async function repeatedSubmissionFailuresEndTheRun() {
  const { translator, submitted } = harness({
    total: 20,
    submit: async () => ({ ok: false, status: 500, error: "Backend is down." }),
  });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();

  assert.equal(translator.isActive(), false);
  assert.equal(translator.state().outcome, "error");
  assert.equal(translator.state().error, "Backend is down.");
  assert.ok(submitted.length < 20, "a dead backend must not be asked for every page");
}

async function startIsIdempotentAndRefusesUnsupportedWork() {
  const { translator, submitted } = harness({ total: 6 });

  await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();
  const again = await translator.start({ workId: WORK, templateUrl: page(0) });
  await settle();

  assert.deepEqual(again, { ok: true, started: false, total: 6 });
  assert.equal(submitted.length, MAX_IN_FLIGHT, "a duplicate start resubmitted pages");

  assert.deepEqual(
    await translator.start({
      workId: WORK,
      templateUrl: `https://i.pximg.net/img-original/img/2025/11/05/00/32/09/${WORK}_p0.png`,
    }),
    { ok: false, reason: "unsupported-image" }
  );
  assert.deepEqual(await translator.start({ workId: null, templateUrl: page(0) }), {
    ok: false,
    reason: "no-work",
  });
}

async function singlePageWorksAreRefused() {
  const { translator, submitted } = harness({ total: 1 });

  assert.deepEqual(await translator.start({ workId: WORK, templateUrl: page(0) }), {
    ok: false,
    reason: "single-page",
  });
  assert.deepEqual(submitted, []);
}

async function inspectReportsTheCountWithoutStarting() {
  const { translator, submitted } = harness({ total: 12 });

  assert.deepEqual(await translator.inspect({ workId: WORK, templateUrl: page(3) }), {
    ok: true,
    total: 12,
    currentPage: 3,
  });
  assert.deepEqual(submitted, []);
  assert.equal(translator.isActive(), false);
}

(async () => {
  readingOrder();
  await coversEveryPageExactlyOnceStartingAtTheReader();
  await neverExceedsTheSubmissionWindow();
  await reportsProgressAgainstTheKnownTotal();
  await failedPagesAreCountedAndTheRunContinues();
  await scansToTheEndOfTheWorkWithoutAPageCount();
  await stoppingCancelsEveryOutstandingPage();
  await leavingTheWorkCancelsAndClearsTheRun();
  await pageSubmittedAfterStoppingIsCancelledAtOnce();
  await repeatedSubmissionFailuresEndTheRun();
  await startIsIdempotentAndRefusesUnsupportedWork();
  await singlePageWorksAreRefused();
  await inspectReportsTheCountWithoutStarting();
  console.log(
    "batch: reading order, window, progress, end of work, and cancellation cases passed"
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
