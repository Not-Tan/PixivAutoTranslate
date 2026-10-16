from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

from .models import JobEvent, JobSnapshot, JobStage, TranslationResult

TERMINAL_STAGES = frozenset({JobStage.COMPLETED, JobStage.FAILED})
# A finished job is kept far longer than the seconds an extension needs between
# reading the terminal snapshot and fetching the rendered PNG, and longer than
# the abandonment window, so a live client never meets a 404.
TERMINAL_RETENTION_SECONDS = 900.0
# Bounds a whole-work run: every record holds its rendered PNG, so without a cap
# translating a hundred pages pins a hundred megabytes until the backend
# restarts. Must stay comfortably above the extension's batch window.
MAX_TERMINAL_JOBS = 64


@dataclass
class JobRecord:
    id: str
    stage: JobStage = JobStage.QUEUED
    message: str = "Image accepted"
    progress: float = 0.0
    revision: int = 0
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    events: list[JobEvent] = field(default_factory=list)
    result: TranslationResult | None = None
    rendered_image: bytes | None = None
    error: str | None = None
    content_hash: str | None = None
    last_seen: float = field(default_factory=monotonic)


class JobStore:
    """In-memory development store; replace with a durable queue in production."""

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._jobs: dict[str, JobRecord] = {}
        self._clock = clock

    def create(self) -> JobRecord:
        # Submission is the only point the store grows, so eviction is amortised
        # here and never runs underneath a poll.
        self._evict_terminal()
        job = JobRecord(id=uuid4().hex, last_seen=self._clock())
        self._jobs[job.id] = job
        self.add_event(job.id, JobStage.QUEUED, "Image accepted", 0.0)
        return job

    def _evict_terminal(self) -> None:
        """Forget finished jobs. Queued and processing jobs are never dropped."""

        now = self._clock()
        terminal = [
            job for job in self._jobs.values() if job.stage in TERMINAL_STAGES
        ]
        expired = {
            job.id
            for job in terminal
            if now - job.last_seen > TERMINAL_RETENTION_SECONDS
        }
        surviving = [job for job in terminal if job.id not in expired]
        if len(surviving) > MAX_TERMINAL_JOBS:
            surviving.sort(key=lambda job: job.last_seen)
            expired.update(
                job.id for job in surviving[: len(surviving) - MAX_TERMINAL_JOBS]
            )
        for job_id in expired:
            del self._jobs[job_id]

    def retained(self) -> dict[str, int]:
        """Job counts for /health, so a long run's memory use stays observable."""

        terminal = [job for job in self._jobs.values() if job.stage in TERMINAL_STAGES]
        return {
            "jobs": len(self._jobs),
            "terminal": len(terminal),
            "rendered_bytes": sum(
                len(job.rendered_image) for job in terminal if job.rendered_image
            ),
        }

    def get(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    def touch(self, job_id: str) -> None:
        """Record that a client is still waiting for this job."""
        job = self._jobs.get(job_id)
        if job is not None:
            job.last_seen = self._clock()

    def add_event(
        self,
        job_id: str,
        stage: JobStage,
        message: str,
        progress: float,
        payload: dict | None = None,
    ) -> JobEvent:
        job = self._jobs[job_id]
        if job.stage in {JobStage.COMPLETED, JobStage.FAILED} and job.events:
            return job.events[-1]
        job.revision += 1
        job.stage = stage
        job.message = message
        job.progress = progress
        job.updated_at = datetime.now(timezone.utc)
        event = JobEvent(
            sequence=job.revision,
            stage=stage,
            message=message,
            progress=progress,
            payload=payload,
        )
        job.events.append(event)
        return event

    def complete(
        self,
        job_id: str,
        result: TranslationResult,
        rendered_image: bytes | None,
        message: str,
    ) -> JobEvent:
        """Attach every result artifact before publishing the terminal revision."""

        job = self._jobs[job_id]
        if job.stage in {JobStage.COMPLETED, JobStage.FAILED} and job.events:
            return job.events[-1]
        job.result = result
        job.rendered_image = rendered_image
        job.error = None
        return self.add_event(
            job_id,
            JobStage.COMPLETED,
            message,
            1.0,
            # Keep the model reference here; SSE serializes it only when requested.
            {"result": result},
        )

    def fail(self, job_id: str, message: str) -> JobEvent:
        job = self._jobs[job_id]
        if job.stage in {JobStage.COMPLETED, JobStage.FAILED} and job.events:
            return job.events[-1]
        job.error = message
        return self.add_event(job_id, JobStage.FAILED, message, 1.0)

    def snapshot(self, job_id: str) -> JobSnapshot | None:
        job = self.get(job_id)
        if job is None:
            return None
        return JobSnapshot(
            id=job.id,
            stage=job.stage,
            message=job.message,
            progress=job.progress,
            revision=job.revision,
            updated_at=job.updated_at,
            result=job.result,
            error=job.error,
        )
