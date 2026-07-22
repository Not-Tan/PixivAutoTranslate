from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from time import perf_counter

from .cache import ResultCache
from .models import JobStage, TranslationResult
from .pipeline import ProgressCallback, TranslationPipeline
from .translators import TranslationMode


@dataclass(frozen=True)
class RunOutcome:
    result: TranslationResult
    cache_hit: bool
    content_hash: str
    rendered_image_bytes: bytes | None = None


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
        translation_mode: TranslationMode = "fast",
    ) -> RunOutcome:
        content_hash = self.result_cache.hash_content(image_bytes)
        async with self._processing_gate:
            cache_identity = getattr(self.pipeline, "cache_identity", None)
            variant = (
                await cache_identity(translation_mode)
                if cache_identity is not None
                else f"{translation_mode}:{self.pipeline.__class__.__name__}"
            )
            cache_started = perf_counter()
            cached = await asyncio.to_thread(
                self.result_cache.get, content_hash, source_url, variant
            )
            cache_lookup_ms = (perf_counter() - cache_started) * 1000
            if cached is not None:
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
                rendered_image = cached._rendered_image_bytes
                if (
                    getattr(self.pipeline, "renderer", None) is not None
                    and rendered_image is None
                ):
                    await on_progress(
                        JobStage.INPAINTING,
                        "Rendering cached translation into the source image",
                        0.95,
                        {"cache_hit": True, "mode": "raster"},
                    )
                    rendered_image = await self.pipeline.render_cached(
                        image_bytes, cached
                    )
                cached.diagnostics.backend_pipeline_ms = (
                    cache_lookup_ms + (cached.diagnostics.raster_total_ms or 0)
                )
                return RunOutcome(
                    cached,
                    True,
                    content_hash,
                    rendered_image,
                )

            process_parameters = inspect.signature(self.pipeline.process).parameters
            process_options = {"image_download_ms": image_download_ms}
            if "translation_mode" in process_parameters:
                process_options["translation_mode"] = translation_mode
            result = await self.pipeline.process(
                image_bytes,
                source_url,
                on_progress,
                **process_options,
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
