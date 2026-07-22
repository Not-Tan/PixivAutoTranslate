from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import perf_counter

from .cache import ResultCache
from .models import JobStage, PerformanceDiagnostics, TranslationResult
from .pipeline import ProgressCallback, TranslationPipeline


@dataclass(frozen=True)
class RunOutcome:
    result: TranslationResult
    cache_hit: bool
    content_hash: str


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

    async def process(
        self,
        image_bytes: bytes,
        source_url: str | None,
        on_progress: ProgressCallback,
        image_download_ms: float | None = None,
    ) -> RunOutcome:
        content_hash = self.result_cache.hash_content(image_bytes)
        async with self._processing_gate:
            cache_started = perf_counter()
            cached = await asyncio.to_thread(
                self.result_cache.get, content_hash, source_url
            )
            cache_lookup_ms = (perf_counter() - cache_started) * 1000
            if cached is not None:
                await on_progress(
                    JobStage.DETECTING,
                    "Using cached OCR and translation result",
                    0.9,
                    {"cache_hit": True, "content_hash": content_hash},
                )
                cached = cached.model_copy(
                    update={
                        "source_url": source_url,
                        "diagnostics": PerformanceDiagnostics(
                            cache_hit=True,
                            cache_lookup_ms=cache_lookup_ms,
                            image_download_ms=image_download_ms,
                            backend_pipeline_ms=cache_lookup_ms,
                        ),
                    }
                )
                return RunOutcome(cached, True, content_hash)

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
            )
            return RunOutcome(result, False, content_hash)
