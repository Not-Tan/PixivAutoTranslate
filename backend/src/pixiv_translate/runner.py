from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter

from .cache import ResultCache
from .models import JobStage, TranslationResult
from .pipeline import ProgressCallback, TranslationPipeline


@dataclass(frozen=True)
class RunOutcome:
    result: TranslationResult
    cache_hit: bool
    content_hash: str
    rendered_image_bytes: bytes | None = None


class JobAbandoned(Exception):
    """Nobody was waiting for the job when it reached the front of the queue."""


class TranslationRunner:
    """Serialize expensive jobs and reuse completed image results."""

    def __init__(
        self,
        pipeline: TranslationPipeline,
        result_cache: ResultCache,
    ) -> None:
        self.pipeline = pipeline
        self.result_cache = result_cache
        self._processing_gate = asyncio.Semaphore(1)
        self._waiting: list[object] = []
        self._processing: object | None = None

    def jobs_ahead(self, ticket: object) -> int | None:
        """Count jobs that run before a queued ticket, or None once it left the queue."""
        if ticket not in self._waiting:
            return None
        running = 1 if self._processing is not None else 0
        return self._waiting.index(ticket) + running

    def is_processing(self, ticket: object) -> bool:
        return self._processing is not None and self._processing == ticket

    async def process(
        self,
        image_bytes: bytes,
        source_url: str | None,
        on_progress: ProgressCallback,
        image_download_ms: float | None = None,
        *,
        ticket: object | None = None,
        still_wanted: Callable[[], bool] | None = None,
        timeout_seconds: float | None = None,
    ) -> RunOutcome:
        content_hash = self.result_cache.hash_content(image_bytes)
        cache_identity = getattr(self.pipeline, "cache_identity", None)
        variant = (
            await cache_identity()
            if cache_identity is not None
            else self.pipeline.__class__.__name__
        )
        # An already translated page never waits behind unrelated queued work.
        cached = await self._cached_outcome(
            image_bytes,
            content_hash,
            source_url,
            variant,
            on_progress,
            image_download_ms,
            render_missing=False,
        )
        if cached is not None:
            return cached

        ticket = object() if ticket is None else ticket
        self._waiting.append(ticket)
        try:
            await self._processing_gate.acquire()
        finally:
            self._waiting.remove(ticket)
        try:
            if still_wanted is not None and not still_wanted():
                raise JobAbandoned()
            self._processing = ticket
            # The watchdog bounds this job's own work, never its wait in the queue,
            # and cancelling a hung job frees the queue for the next page.
            async with asyncio.timeout(timeout_seconds):
                return await self._process_exclusively(
                    image_bytes,
                    content_hash,
                    source_url,
                    variant,
                    on_progress,
                    image_download_ms,
                )
        finally:
            self._processing = None
            self._processing_gate.release()

    async def _process_exclusively(
        self,
        image_bytes: bytes,
        content_hash: str,
        source_url: str | None,
        variant: str,
        on_progress: ProgressCallback,
        image_download_ms: float | None,
    ) -> RunOutcome:
        # A duplicate that queued behind the first copy of this image finds its
        # result here instead of repeating OCR and translation.
        cached = await self._cached_outcome(
            image_bytes,
            content_hash,
            source_url,
            variant,
            on_progress,
            image_download_ms,
            render_missing=True,
        )
        if cached is not None:
            return cached

        result = await self.pipeline.process(
            image_bytes,
            source_url,
            on_progress,
            image_download_ms=image_download_ms,
        )
        await asyncio.to_thread(
            self.result_cache.put,
            content_hash,
            source_url,
            result,
            variant,
        )
        return RunOutcome(
            result,
            False,
            content_hash,
            result._rendered_image_bytes,
        )

    async def _cached_outcome(
        self,
        image_bytes: bytes,
        content_hash: str,
        source_url: str | None,
        variant: str,
        on_progress: ProgressCallback,
        image_download_ms: float | None,
        *,
        render_missing: bool,
    ) -> RunOutcome | None:
        cache_started = perf_counter()
        cached = await asyncio.to_thread(
            self.result_cache.get, content_hash, source_url, variant
        )
        cache_lookup_ms = (perf_counter() - cache_started) * 1000
        if cached is None:
            return None
        rendered_image = cached._rendered_image_bytes
        needs_render = (
            getattr(self.pipeline, "renderer", None) is not None
            and rendered_image is None
        )
        # Rendering is CPU work, so it waits for its turn in the queue.
        if needs_render and not render_missing:
            return None

        await on_progress(
            JobStage.DETECTING,
            "Using cached OCR and translation result",
            0.9,
            {"cache_hit": True, "content_hash": content_hash},
        )
        cached.source_url = source_url
        cached.diagnostics = cached.diagnostics.model_copy(
            update={
                "cache_hit": True,
                "cache_lookup_ms": cache_lookup_ms,
                "image_download_ms": image_download_ms,
            }
        )
        if needs_render:
            await on_progress(
                JobStage.INPAINTING,
                "Rendering cached translation into the source image",
                0.95,
                {"cache_hit": True, "mode": "raster"},
            )
            rendered_image = await self.pipeline.render_cached(image_bytes, cached)
        cached.diagnostics.backend_pipeline_ms = (
            cache_lookup_ms + (cached.diagnostics.raster_total_ms or 0)
        )
        return RunOutcome(
            cached,
            True,
            content_hash,
            rendered_image,
        )
