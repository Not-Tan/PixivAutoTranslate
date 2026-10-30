from __future__ import annotations

import asyncio
import heapq
import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from time import perf_counter

from .cache import ResultCache
from .models import JobStage, TranslationResult, RegionEdit, PerformanceDiagnostics
from .image_identity import artwork_identity
from .pipeline import ProgressCallback, TranslationPipeline


class JobPriority(IntEnum):
    """Lower values run first, so a prefetched page never delays one on screen."""

    VISIBLE = 0
    PREFETCH = 1


@dataclass(order=True)
class _Waiter:
    priority: int
    arrival: int
    ticket: object = field(compare=False)
    turn: asyncio.Future = field(compare=False)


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
        self._busy = False
        self._waiting: list[_Waiter] = []
        self._arrivals = itertools.count()
        self._processing: object | None = None

    def jobs_ahead(self, ticket: object) -> int | None:
        """Count jobs that run before a queued ticket, or None once it left the queue."""
        for position, waiter in enumerate(sorted(self._waiting)):
            if waiter.ticket == ticket:
                return position + (1 if self._busy else 0)
        return None

    def is_processing(self, ticket: object) -> bool:
        return self._processing is not None and self._processing == ticket

    async def lookup_source(self, source_url: str, image_width: int | None = None, image_height: int | None = None) -> RunOutcome | None:
        if artwork_identity(source_url) is None:
            return None
        started = perf_counter()
        # Metadata only: resolving the installed model digest never runs inference.
        variant = await self.pipeline.cache_identity()
        entry = await asyncio.to_thread(
            self.result_cache.get_by_source, source_url, variant, image_width, image_height,
            require_rendered=getattr(self.pipeline, "renderer", None) is not None,
        )
        if entry is None:
            return None
        result = entry.result
        self._cache_diagnostics(result, (perf_counter() - started) * 1000, 0)
        result.diagnostics.backend_pipeline_ms = (perf_counter() - started) * 1000
        # Keep the cached source URL/hash so corrections fetch the exact source
        # used for the saved OCR boxes, even when the viewer shows another size.
        result.source_url = entry.source_url
        return RunOutcome(result, True, entry.content_hash, result._rendered_image_bytes)

    @staticmethod
    def _cache_diagnostics(result: TranslationResult, lookup_ms: float, download_ms: float | None) -> None:
        previous = result.diagnostics
        result.diagnostics = PerformanceDiagnostics(
            cache_hit=True, ocr_cache_hit=True, translation_cache_hit=True,
            cache_lookup_ms=lookup_ms, image_download_ms=download_ms,
            ocr_total_ms=0, manga_ocr_total_ms=0, translation_total_ms=0,
            ollama_model_load_ms=0, raster_total_ms=0,
            translation_model=result.translation_model,
            translation_model_digest=previous.translation_model_digest,
            rendered_image_bytes=len(result._rendered_image_bytes or b""),
        )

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
        priority: JobPriority = JobPriority.VISIBLE,
        correction: tuple[TranslationResult, RegionEdit] | None = None,
    ) -> RunOutcome:
        content_hash = self.result_cache.hash_content(image_bytes)
        cache_identity = getattr(self.pipeline, "cache_identity", None)
        variant = (
            await cache_identity()
            if cache_identity is not None
            else self.pipeline.__class__.__name__
        )
        # An already translated page never waits behind unrelated queued work.
        cached = None if correction else await self._cached_outcome(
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
        await self._wait_for_turn(ticket, priority)
        try:
            if still_wanted is not None and not still_wanted():
                raise JobAbandoned()
            self._processing = ticket
            # The watchdog bounds this job's own work, never its wait in the queue,
            # and cancelling a hung job frees the queue for the next page.
            async with asyncio.timeout(timeout_seconds):
                if correction is not None:
                    previous, edit = correction
                    latest = await asyncio.to_thread(self.result_cache.get, content_hash, source_url, variant)
                    if latest is not None and latest.edit_revision != previous.edit_revision:
                        raise ValueError("This page has newer corrections. Translate the image again to load them before editing.")
                    result = await self.pipeline.revise(image_bytes, previous, edit, on_progress)
                    await asyncio.to_thread(self.result_cache.put, content_hash, source_url, result, variant)
                    return RunOutcome(result, False, content_hash, result._rendered_image_bytes)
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
            self._hand_over()

    async def _wait_for_turn(self, ticket: object, priority: JobPriority) -> None:
        """Wait for the single processing slot: pages on screen first, then
        arrival order. A running job is never interrupted."""
        if not self._busy:
            self._busy = True
            return
        turn = asyncio.get_running_loop().create_future()
        waiter = _Waiter(priority, next(self._arrivals), ticket, turn)
        heapq.heappush(self._waiting, waiter)
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():
                # Cancelled just as the slot arrived: pass it on, or the queue stalls.
                self._hand_over()
            elif waiter in self._waiting:
                self._waiting.remove(waiter)
                heapq.heapify(self._waiting)
            raise

    def _hand_over(self) -> None:
        """Give the slot to the most urgent waiter, or free it."""
        while self._waiting:
            waiter = heapq.heappop(self._waiting)
            if not waiter.turn.done():
                waiter.turn.set_result(None)
                return
        self._busy = False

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
        self._cache_diagnostics(cached, cache_lookup_ms, image_download_ms)
        if needs_render:
            await on_progress(
                JobStage.INPAINTING,
                "Rendering cached translation into the source image",
                0.95,
                {"cache_hit": True, "mode": "raster"},
            )
            rendered_image = await self.pipeline.render_cached(image_bytes, cached)
        cached.diagnostics.backend_pipeline_ms = (perf_counter() - cache_started) * 1000
        return RunOutcome(
            cached,
            True,
            content_hash,
            rendered_image,
        )
