from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

from .models import JobEvent, JobSnapshot, JobStage, TranslationResult


@dataclass
class JobRecord:
    id: str
    stage: JobStage = JobStage.QUEUED
    events: list[JobEvent] = field(default_factory=list)
    result: TranslationResult | None = None
    rendered_image: bytes | None = None
    error: str | None = None


class JobStore:
    """In-memory development store; replace with a durable queue in production."""

    def __init__(self) -> None:
        self._jobs: dict[str, JobRecord] = {}

    def create(self) -> JobRecord:
        job = JobRecord(id=uuid4().hex)
        self._jobs[job.id] = job
        self.add_event(job.id, JobStage.QUEUED, "Image accepted", 0.0)
        return job

    def get(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    def add_event(
        self,
        job_id: str,
        stage: JobStage,
        message: str,
        progress: float,
        payload: dict | None = None,
    ) -> JobEvent:
        job = self._jobs[job_id]
        job.stage = stage
        event = JobEvent(
            sequence=len(job.events) + 1,
            stage=stage,
            message=message,
            progress=progress,
            payload=payload,
        )
        job.events.append(event)
        return event

    def snapshot(self, job_id: str) -> JobSnapshot | None:
        job = self.get(job_id)
        if job is None:
            return None
        return JobSnapshot(id=job.id, stage=job.stage, result=job.result, error=job.error)
