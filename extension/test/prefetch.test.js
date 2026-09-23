const assert = require("node:assert/strict");

require("../prefetch.js");

const { createPrefetcher, nextPageUrls, pageUrlFor, workIdFromRoute } =
  globalThis.PixivAutoTranslatePrefetch;

const WORK = "137104895";
const page = (number, work = WORK) =>
  `https://i.pximg.net/img-master/img/2025/11/05/00/32/09/${work}_p${number}_master1200.jpg`;
const settle = () => new Promise((resolve) => setImmediate(resolve));

function harness({ lastPage = Infinity, submit } = {}) {
  const submitted = [];
  const cancelled = [];
  const prefetcher = createPrefetcher({
    submit:
      submit ||
      (async (url) => {
        submitted.push(url);
        const number = Number(/_p(\d+)_/.exec(url)[1]);
        return number > lastPage
          ? { ok: false, status: 404, error: "Pixiv image fetch failed (404)." }
          : { ok: true, job: { id: url } };
      }),
    watch: (job, pollIntervalMs) => {
      assert.equal(pollIntervalMs, 20_000);
      return { cancel: () => cancelled.push(job.id) };
    },
  });
  return { prefetcher, submitted, cancelled };
}

function urlHelpers() {
  assert.equal(workIdFromRoute({ pathname: `/artworks/${WORK}` }), WORK);
  assert.equal(workIdFromRoute({ pathname: `/en/artworks/${WORK}` }), WORK);
  assert.equal(workIdFromRoute({ pathname: "/users/42" }), null);

  assert.deepEqual(nextPageUrls(page(9), WORK, 2), [page(10), page(11)]);
  assert.deepEqual(nextPageUrls(page(9), "999", 2), []);
  assert.deepEqual(
    nextPageUrls(
      `https://i.pximg.net/img-original/img/2025/11/05/00/32/09/${WORK}_p9.png`,
      WORK,
      2
    ),
    []
  );

  // The batch driver rewrites to arbitrary pages, forwards and backwards.
  assert.equal(pageUrlFor(page(9), WORK, 0), page(0));
  assert.equal(pageUrlFor(page(9), WORK, 23), page(23));
  assert.equal(pageUrlFor(page(9), WORK, 9), page(9));
  assert.equal(pageUrlFor(page(9), WORK, -1), null);
  assert.equal(pageUrlFor(page(9), WORK, 1.5), null);
  assert.equal(pageUrlFor(page(9), "999", 2), null);
}

async function requestsEachUpcomingPageOnce() {
  const { prefetcher, submitted } = harness();

  prefetcher.update({ workId: WORK, visibleUrls: [page(1)], pagesAhead: 2 });
  prefetcher.update({ workId: WORK, visibleUrls: [page(1)], pagesAhead: 2 });
  await settle();
  assert.deepEqual(submitted, [page(2), page(3)]);

  // Two pages on screen: look ahead of the furthest one.
  prefetcher.update({ workId: WORK, visibleUrls: [page(3), page(2)], pagesAhead: 2 });
  await settle();
  assert.deepEqual(submitted, [page(2), page(3), page(4), page(5)]);
}

async function stopsAtTheLastPageOfTheWork() {
  const { prefetcher, submitted } = harness({ lastPage: 4 });

  prefetcher.update({ workId: WORK, visibleUrls: [page(3)], pagesAhead: 2 });
  await settle();
  prefetcher.update({ workId: WORK, visibleUrls: [page(4)], pagesAhead: 3 });
  await settle();

  assert.deepEqual(submitted, [page(4), page(5)]);
}

async function leavingTheWorkCancelsItsPages() {
  const { prefetcher, submitted, cancelled } = harness();

  prefetcher.update({ workId: WORK, visibleUrls: [page(0)], pagesAhead: 2 });
  await settle();
  prefetcher.followWork(WORK);
  assert.deepEqual(cancelled, []);

  prefetcher.update({ workId: "5", visibleUrls: [page(0, "5")], pagesAhead: 1 });
  await settle();
  assert.deepEqual(cancelled, [page(1), page(2)]);
  assert.deepEqual(submitted.slice(2), [page(1, "5")]);

  prefetcher.cancelAll();
  assert.deepEqual(cancelled, [page(1), page(2), page(1, "5")]);
}

async function pageSubmittedAfterLeavingIsCancelledAtOnce() {
  let finishSubmit;
  const { prefetcher, cancelled } = harness({
    submit: () => new Promise((resolve) => (finishSubmit = resolve)),
  });

  prefetcher.update({ workId: WORK, visibleUrls: [page(0)], pagesAhead: 1 });
  prefetcher.cancelAll();
  finishSubmit({ ok: true, job: { id: "late" } });
  await settle();

  assert.deepEqual(cancelled, ["late"]);
}

async function nothingIsRequestedWhenTurnedOff() {
  const { prefetcher, submitted } = harness();

  prefetcher.update({ workId: WORK, visibleUrls: [page(0)], pagesAhead: 0 });
  prefetcher.update({ workId: null, visibleUrls: [page(0)], pagesAhead: 2 });
  await settle();

  assert.deepEqual(submitted, []);
}

(async () => {
  urlHelpers();
  await requestsEachUpcomingPageOnce();
  await stopsAtTheLastPageOfTheWork();
  await leavingTheWorkCancelsItsPages();
  await pageSubmittedAfterLeavingIsCancelledAtOnce();
  await nothingIsRequestedWhenTurnedOff();
  console.log("prefetch: page lookahead, end of work, and cancellation cases passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
