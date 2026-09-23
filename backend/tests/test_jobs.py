import unittest

from pixiv_translate.jobs import (
    MAX_TERMINAL_JOBS,
    TERMINAL_RETENTION_SECONDS,
    JobStore,
)
from pixiv_translate.models import JobStage, PerformanceDiagnostics, TranslationResult


class FakeClock:
    """The store ages jobs off a monotonic clock, so tests drive it directly."""

    def __init__(self, value: float = 1_000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def _result() -> TranslationResult:
    return TranslationResult(
        image_width=10,
        image_height=10,
        regions=[],
        diagnostics=PerformanceDiagnostics(),
    )


class JobStoreRetentionTest(unittest.TestCase):
    """A whole-work run must not grow the store without bound."""

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.store = JobStore(clock=self.clock)

    def _completed(self, rendered: bytes | None = b"png") -> str:
        job = self.store.create()
        self.store.complete(job.id, _result(), rendered, "done")
        # Distinct timestamps make least-recently-polled ordering unambiguous.
        self.clock.advance(1)
        return job.id

    def test_queued_and_processing_jobs_are_never_evicted(self) -> None:
        held = [self.store.create().id for _ in range(3)]
        self.clock.advance(TERMINAL_RETENTION_SECONDS * 10)
        for _ in range(MAX_TERMINAL_JOBS + 5):
            self.store.create()
        for job_id in held:
            self.assertIsNotNone(self.store.get(job_id), "a queued job was dropped")

    def test_a_completed_job_survives_the_next_submission(self) -> None:
        completed = self._completed()
        self.store.create()
        self.assertIsNotNone(self.store.get(completed))
        self.assertIsNotNone(self.store.get(completed).rendered_image)

    def test_expired_terminal_jobs_are_dropped(self) -> None:
        completed = self._completed()
        self.clock.advance(TERMINAL_RETENTION_SECONDS + 1)
        self.store.create()
        self.assertIsNone(self.store.get(completed))

    def test_a_polled_job_outlives_an_unpolled_one(self) -> None:
        stale = self._completed()
        fresh = self._completed()
        self.clock.advance(TERMINAL_RETENTION_SECONDS + 1)
        self.store.touch(fresh)
        self.store.create()
        self.assertIsNone(self.store.get(stale))
        self.assertIsNotNone(self.store.get(fresh))

    def test_terminal_records_beyond_the_cap_are_dropped_oldest_first(self) -> None:
        completed = [self._completed() for _ in range(MAX_TERMINAL_JOBS + 6)]
        self.store.create()
        surviving = [job_id for job_id in completed if self.store.get(job_id)]
        self.assertEqual(len(surviving), MAX_TERMINAL_JOBS)
        self.assertEqual(surviving, completed[-MAX_TERMINAL_JOBS:])

    def test_a_batch_sized_run_keeps_every_recent_page(self) -> None:
        """The cap must stay clear of any plausible in-flight window."""

        pages = [self._completed() for _ in range(24)]
        self.store.create()
        for job_id in pages:
            self.assertIsNotNone(self.store.get(job_id))
            self.assertIsNotNone(self.store.get(job_id).rendered_image)

    def test_failed_jobs_are_evicted_too(self) -> None:
        job = self.store.create()
        self.store.fail(job.id, "nope")
        self.assertEqual(self.store.get(job.id).stage, JobStage.FAILED)
        self.clock.advance(TERMINAL_RETENTION_SECONDS + 1)
        self.store.create()
        self.assertIsNone(self.store.get(job.id))

    def test_retained_reports_counts_and_rendered_bytes(self) -> None:
        self._completed(b"1234")
        self._completed(None)
        self.store.create()
        retained = self.store.retained()
        self.assertEqual(retained["jobs"], 3)
        self.assertEqual(retained["terminal"], 2)
        self.assertEqual(retained["rendered_bytes"], 4)


if __name__ == "__main__":
    unittest.main()
