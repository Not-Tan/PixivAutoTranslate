from __future__ import annotations

import asyncio
import hashlib
import math
import re
from difflib import SequenceMatcher
from dataclasses import dataclass, replace
from io import BytesIO
from time import perf_counter
from typing import Awaitable, Callable

from PIL import Image, ImageFilter, UnidentifiedImageError
from pydantic import TypeAdapter

from .glossary import TranslationGlossary
from .models import (
    BoundingBox,
    JobStage,
    PerformanceDiagnostics,
    TextRegion,
    TranslationResult,
    RegionEdit,
)
from .ocr import MockTextExtractor, RecognizedRegion, TextExtractor, OcrExtraction, OcrTimings, PaddleOcrExtractor, is_recovery_candidate
from .refiners import BlockRefiner, RefinementTimings
from .rendering import RasterRenderer, RasterTimings
from .translators import MockTranslator, Translator
from .stage_cache import StageCache

try:
    import numpy as np
except ImportError:  # pragma: no cover - backend image extras install NumPy
    np = None


ProgressCallback = Callable[[JobStage, str, float, dict | None], Awaitable[None]]


@dataclass(frozen=True)
class _InkStyleSignature:
    vector: tuple[float, ...]
    confidence: float

    def agrees_with(self, other: "_InkStyleSignature", threshold: float = 0.78) -> bool:
        if self.confidence < 0.50 or other.confidence < 0.50:
            return False
        dot = sum(first * second for first, second in zip(self.vector, other.vector))
        first_norm = math.sqrt(sum(value * value for value in self.vector))
        second_norm = math.sqrt(sum(value * value for value in other.vector))
        if first_norm <= 0 or second_norm <= 0:
            return False
        return dot / (first_norm * second_norm) >= threshold


class TranslationPipeline:
    VERTICAL_OVERLAY_ASPECT_RATIO = 0.55
    MAX_VERTICAL_OVERLAY_WIDTH = 0.48
    MAX_MERGED_VERTICAL_BLOCK_WIDTH = 0.36
    MIN_TINY_BLOCK_AREA = 0.001
    MIN_TINY_BLOCK_CONFIDENCE = 0.75
    MIN_BLOCK_CONFIDENCE = 0.30
    MIN_UNCORROBORATED_MANGA_CONFIDENCE = 0.55
    _JAPANESE_TEXT = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]")

    def __init__(
        self,
        extractor: TextExtractor | None = None,
        translator: Translator | None = None,
        block_refiner: BlockRefiner | None = None,
        renderer: RasterRenderer | None = None,
        glossary: TranslationGlossary | None = None,
        stage_cache: StageCache | None = None,
        ocr_namespace: str = "default",
        page_namespace: str = "default",
    ) -> None:
        self.extractor = extractor or MockTextExtractor()
        self.translator = translator or MockTranslator()
        self.block_refiner = block_refiner
        self.renderer = renderer
        self.glossary = glossary or TranslationGlossary()
        self.stage_cache = stage_cache
        self.ocr_namespace = ocr_namespace
        self.page_namespace = page_namespace

    async def page_key(self, image_bytes: bytes) -> str:
        return StageCache.key("page-v2-pixel-recovery", hashlib.sha256(image_bytes).hexdigest(), self.ocr_namespace,
                              self.page_namespace, await self.cache_identity())

    async def save_page(self, image_bytes: bytes, result: TranslationResult) -> None:
        if self.stage_cache is not None:
            payload = result.model_dump(mode="json")
            payload["rendered_image_available"] = False
            await asyncio.to_thread(self.stage_cache.put, "page", await self.page_key(image_bytes), payload)

    async def revise(self, image_bytes: bytes, previous: TranslationResult, edit: RegionEdit,
                     on_progress: ProgressCallback) -> TranslationResult:
        result = previous.model_copy(deep=True)
        result._rendered_image_bytes = None
        result.rendered_image_available = False
        result.diagnostics = PerformanceDiagnostics(ocr_cache_hit=True, translation_cache_hit=True)
        region = next((item for item in result.regions if item.id == edit.region_id), None)
        if region is None:
            raise ValueError("This text region no longer exists. Translate the image again.")
        if edit.action == "source":
            region.original_source_text = region.original_source_text or region.source_text
            region.source_text = edit.text
        if edit.action == "translation":
            region.translated_text = edit.text
            region.translation_status = "edited"
            region.translation_error = None
        else:
            await on_progress(JobStage.TRANSLATING, "Translating the selected region; keeping other regions", 0.65, None)
            try:
                output = await self.translator.translate([region.source_text])
                if len(output.texts) != 1:
                    raise ValueError("Translator returned an invalid region count.")
                region.translated_text = output.texts[0]
                region.translation_error = output.errors.get(0)
                region.translation_status = "failed" if region.translation_error or not region.translated_text else "translated"
                result.diagnostics.translation_total_ms = output.timings.total_ms
                result.diagnostics.translation_repair_count = output.timings.repair_count
                result.translation_model = output.timings.model
                result.diagnostics.translation_model = output.timings.model
                result.diagnostics.translation_model_digest = output.timings.model_digest
                result.diagnostics.translation_prompt_tokens = output.timings.prompt_tokens
                result.diagnostics.translation_output_tokens = output.timings.output_tokens
            except (RuntimeError, OSError, ValueError) as exc:
                region.translated_text = ""
                region.translation_status = "failed"
                region.translation_error = str(exc)
            result.diagnostics.translation_cache_hit = False
        if region.translation_status == "failed":
            region.cleanup_mode = "none"
            region.bubble_bbox = None
            region.covered_pixels = 0
            region.typeset_font_size = None
        result.edit_revision += 1
        await on_progress(JobStage.INPAINTING, "Rendering the corrected page", 0.85, None)
        await self.render_cached(image_bytes, result)
        await self.save_page(image_bytes, result)
        return result

    async def prewarm(self) -> dict[str, str]:
        """Load provider models before the first artwork request."""
        status: dict[str, str] = {}
        providers = [("ocr", self.extractor)]
        if self.block_refiner is not None:
            providers.append(("manga_ocr", self.block_refiner))
        providers.append(("translator", self.translator))
        for name, provider in providers:
            prewarm = getattr(provider, "prewarm", None)
            if prewarm is None:
                status[name] = "not-supported"
                continue
            try:
                await prewarm()
            except Exception as exc:
                status[name] = f"failed: {exc}"
            else:
                provider_status = getattr(provider, "prewarm_status", None)
                status[name] = provider_status if isinstance(provider_status, str) else "ready"
        return status

    async def cache_identity(self) -> str:
        identity = getattr(self.translator, "cache_identity", None)
        if identity is None:
            return self.translator.__class__.__name__
        return await identity()

    async def process(
        self,
        image_bytes: bytes,
        source_url: str | None,
        on_progress: ProgressCallback,
        image_download_ms: float | None = None,
    ) -> TranslationResult:
        pipeline_started = perf_counter()
        decode_started = perf_counter()
        try:
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("The submitted body is not a supported image.") from exc
        image_decode_ms = (perf_counter() - decode_started) * 1000

        if self.stage_cache is not None:
            cached_page = await asyncio.to_thread(self.stage_cache.get, "page", await self.page_key(image_bytes))
            if cached_page is not None:
                try:
                    result = TranslationResult.model_validate(cached_page)
                except ValueError:
                    result = None
                if result is not None:
                    result.source_url = source_url
                    result.diagnostics = PerformanceDiagnostics(
                        ocr_cache_hit=True, translation_cache_hit=True,
                        image_download_ms=image_download_ms, image_decode_ms=image_decode_ms,
                        ocr_total_ms=0, translation_total_ms=0,
                    )
                    await on_progress(JobStage.INPAINTING, "Reusing OCR and translation; rendering page", 0.85, None)
                    await self.render_cached(image_bytes, result)
                    result.diagnostics.backend_pipeline_ms = (perf_counter() - pipeline_started) * 1000
                    return result

        await on_progress(JobStage.DETECTING, "Detecting manga text regions", 0.15, None)
        ocr_key = StageCache.key("ocr-v2-pixel-recovery", hashlib.sha256(image_bytes).hexdigest(), self.ocr_namespace)
        extraction = None
        if self.stage_cache is not None:
            cached_ocr = await asyncio.to_thread(self.stage_cache.get, "ocr", ocr_key)
            if cached_ocr is not None:
                try:
                    extraction = TypeAdapter(OcrExtraction).validate_python(cached_ocr)
                    extraction = OcrExtraction(extraction.regions, OcrTimings())
                except ValueError:
                    pass
        ocr_cache_hit = extraction is not None
        if extraction is None:
            extraction = await self.extractor.extract(image)
            if self.stage_cache is not None:
                await asyncio.to_thread(self.stage_cache.put, "ocr", ocr_key,
                                        TypeAdapter(OcrExtraction).dump_python(extraction, mode="json"))
        raw_regions = extraction.regions
        deduplicated_regions = self._deduplicate_overlapping_regions(raw_regions)
        candidate_regions = [
            region
            for region in deduplicated_regions
            if self._keep_refinement_candidate(region, deduplicated_regions, image)
        ]
        text_blocks = self._group_vertical_text_blocks(candidate_regions, image)
        ordered = self._japanese_reading_order(text_blocks)
        refinement_timings = RefinementTimings()
        if self.block_refiner is not None:
            await on_progress(
                JobStage.RECOGNIZING,
                "Refining vertical and low-confidence text blocks with Manga OCR",
                0.35,
                None,
            )
            refinement = await self.block_refiner.refine(image, ordered)
            ordered = refinement.regions
            refinement_timings = refinement.timings
        # Failed recovery must neither hide unread pixels nor discard readable
        # neighbours that happened to share a grouped block with a blank line.
        ordered = self._readable_after_recovery(ordered, image.size)
        block_count_before_filter = len(ordered)
        ordered = [region for region in ordered if self._keep_text_block(region)]
        filtered_blocks = block_count_before_filter - len(ordered)

        await on_progress(
            JobStage.RECOGNIZING,
            (
                f"Recognized {len(raw_regions)} OCR region(s) into "
                f"{len(ordered)} text block(s); Manga OCR refined "
                f"{refinement_timings.refined_blocks}"
            ),
            0.45,
            {
                "region_count": len(raw_regions),
                "deduplicated_region_count": len(deduplicated_regions),
                "refinement_candidate_count": len(candidate_regions),
                "block_count": len(ordered),
                "filtered_block_count": filtered_blocks,
                "ocr_timings_ms": {
                    "model_load": extraction.timings.model_load_ms,
                    "detection": extraction.timings.detection_ms,
                    "detection_input_width": extraction.timings.detection_input_width,
                    "detection_input_height": extraction.timings.detection_input_height,
                    "detection_passes": extraction.timings.detection_passes,
                    "recognition": extraction.timings.recognition_ms,
                    "recognition_crops": extraction.timings.recognition_crops,
                    "other": extraction.timings.other_ms,
                    "total": extraction.timings.total_ms,
                    "manga_ocr_model_load": refinement_timings.model_load_ms,
                    "manga_ocr_inference": refinement_timings.inference_ms,
                    "manga_ocr_total": refinement_timings.total_ms,
                },
                "manga_ocr": {
                    "selected_blocks": refinement_timings.selected_blocks,
                    "refined_blocks": refinement_timings.refined_blocks,
                    "fallback_blocks": refinement_timings.fallback_blocks,
                    "error": refinement_timings.error,
                },
                "recognized_text": [
                    {
                        "text": region.source_text,
                        "confidence": region.confidence,
                        "orientation": region.orientation,
                        "recognition_provider": region.recognition_provider,
                        "recognition_missing": region.recognition_missing,
                        "source_bbox": region.bbox.model_dump(),
                        "source_segment_bboxes": [
                            box.model_dump()
                            for box in self._source_segment_bboxes(region)
                        ],
                    }
                    for region in raw_regions
                ],
                "text_blocks": [
                    {
                        "text": region.source_text,
                        "segments": list(
                            region.source_segments or (region.source_text,)
                        ),
                        "paddle_text": (
                            "\n".join(region.source_segments)
                            if region.recognition_provider == "mangaocr"
                            else region.source_text
                        ),
                        "confidence": region.confidence,
                        "orientation": region.orientation,
                        "recognition_provider": region.recognition_provider,
                        "source_bbox": region.bbox.model_dump(),
                        "overlay_bbox": self._overlay_bbox(region).model_dump(),
                    }
                    for region in ordered
                ],
            },
        )
        source_text = [region.source_text for region in ordered]

        translation_message = getattr(self.translator, "progress_message", None)
        await on_progress(
            JobStage.TRANSLATING,
            translation_message if isinstance(translation_message, str) else "Translating with page context",
            0.65, None,
        )
        translation = await self.translator.translate(source_text)
        if len(translation.texts) != len(ordered):
            raise ValueError("Translator returned a different number of regions.")

        result_regions = [
            TextRegion(
                id=f"region-{index + 1}",
                source_bbox=region.bbox,
                overlay_bbox=self._overlay_bbox(region),
                source_segment_bboxes=list(self._source_segment_bboxes(region)),
                source_text=region.source_text,
                source_segments=list(
                    region.source_segments or (region.source_text,)
                ),
                translated_text=translated,
                translation_status="failed" if index in translation.errors or not translated.strip() else "translated",
                translation_error=translation.errors.get(index),
                confidence=region.confidence,
                orientation=region.orientation,
                recognition_provider=region.recognition_provider,
            )
            for index, (region, translated) in enumerate(
                zip(ordered, translation.texts, strict=True)
            )
        ]
        await on_progress(
            JobStage.INPAINTING,
            (
                "Detecting text containers, cleaning Japanese glyphs, and "
                "typesetting English"
                if self.renderer is not None
                else "Preparing non-destructive client overlays"
            ),
            0.85,
            {"mode": "raster" if self.renderer is not None else "dom-overlay"},
        )
        raster_timings = RasterTimings()
        rendered_image: bytes | None = None
        # Save text before rendering, so a rendering failure can reuse all AI work.
        text_result = TranslationResult(
            image_width=image.width, image_height=image.height, source_url=source_url,
            translation_model=translation.timings.model, regions=result_regions,
        )
        await self.save_page(image_bytes, text_result)
        if self.renderer is not None:
            rasterization = await asyncio.to_thread(
                self.renderer.render,
                image.copy(),
                result_regions,
            )
            result_regions = rasterization.regions
            raster_timings = rasterization.timings
            rendered_image = rasterization.image_bytes

        diagnostics = PerformanceDiagnostics(
            ocr_cache_hit=ocr_cache_hit,
            image_download_ms=image_download_ms,
            image_decode_ms=image_decode_ms,
            ocr_model_load_ms=extraction.timings.model_load_ms,
            ocr_recognition_model=getattr(
                self.extractor, "recognition_model", None
            ),
            ocr_detection_ms=extraction.timings.detection_ms,
            ocr_detection_input_width=extraction.timings.detection_input_width,
            ocr_detection_input_height=extraction.timings.detection_input_height,
            ocr_detection_passes=extraction.timings.detection_passes,
            ocr_recognition_ms=extraction.timings.recognition_ms,
            ocr_recognition_crops=extraction.timings.recognition_crops,
            ocr_filtered_blocks=filtered_blocks,
            ocr_other_ms=extraction.timings.other_ms,
            ocr_total_ms=extraction.timings.total_ms,
            manga_ocr_model_load_ms=refinement_timings.model_load_ms,
            manga_ocr_inference_ms=refinement_timings.inference_ms,
            manga_ocr_total_ms=refinement_timings.total_ms,
            manga_ocr_selected_blocks=refinement_timings.selected_blocks,
            manga_ocr_refined_blocks=refinement_timings.refined_blocks,
            manga_ocr_fallback_blocks=refinement_timings.fallback_blocks,
            manga_ocr_error=refinement_timings.error,
            translation_total_ms=translation.timings.total_ms,
            ollama_total_ms=translation.timings.ollama_total_ms,
            ollama_model_load_ms=translation.timings.model_load_ms,
            ollama_prompt_eval_ms=translation.timings.prompt_eval_ms,
            ollama_eval_ms=translation.timings.eval_ms,
            translation_model=translation.timings.model,
            translation_model_digest=translation.timings.model_digest,
            translation_prompt_tokens=translation.timings.prompt_tokens,
            translation_output_tokens=translation.timings.output_tokens,
            translation_tokens_per_second=translation.timings.tokens_per_second,
            translation_repair_count=translation.timings.repair_count,
            translation_prime_ms=translation.timings.prime_ms,
            bubble_detection_ms=(
                raster_timings.bubble_detection_ms if self.renderer else None
            ),
            text_mask_ms=raster_timings.text_mask_ms if self.renderer else None,
            cleanup_ms=raster_timings.cleanup_ms if self.renderer else None,
            typesetting_ms=(raster_timings.typesetting_ms if self.renderer else None),
            raster_encoding_ms=(raster_timings.encoding_ms if self.renderer else None),
            raster_total_ms=raster_timings.total_ms if self.renderer else None,
            rendered_image_bytes=(len(rendered_image) if rendered_image else None),
            backend_pipeline_ms=(perf_counter() - pipeline_started) * 1000,
        )
        result = TranslationResult(
            image_width=image.width,
            image_height=image.height,
            source_url=source_url,
            translation_model=translation.timings.model,
            regions=result_regions,
            rendered_image_available=rendered_image is not None,
            diagnostics=diagnostics,
        )
        result._rendered_image_bytes = rendered_image
        return result

    @classmethod
    def _keep_text_block(cls, region: RecognizedRegion) -> bool:
        if region.recognition_missing:
            return False
        compact = "".join(region.source_text.split())
        if not compact:
            return False

        area = region.bbox.width * region.bbox.height
        if len(compact) == 1:
            return (
                cls._single_japanese_character(compact)
                and region.confidence >= 0.75
                and area >= 0.0005
            )
        if area < cls.MIN_TINY_BLOCK_AREA:
            return (
                region.confidence >= cls.MIN_TINY_BLOCK_CONFIDENCE
                and len(compact) >= 2
            )
        if region.confidence < cls.MIN_BLOCK_CONFIDENCE:
            return False

        has_japanese = bool(cls._JAPANESE_TEXT.search(region.source_text))
        if not has_japanese:
            return region.confidence >= 0.70 and len(compact) >= 2

        if region.recognition_provider == "mangaocr" and region.source_segments:
            paddle_text = "".join(region.source_segments)
            if (
                not cls._JAPANESE_TEXT.search(paddle_text)
                and region.confidence < cls.MIN_UNCORROBORATED_MANGA_CONFIDENCE
            ):
                return False
        return True

    @classmethod
    def _keep_refinement_candidate(
        cls, region: RecognizedRegion,
        neighbors: list[RecognizedRegion] | None = None,
        image: Image.Image | None = None,
    ) -> bool:
        """Discard isolated recognition noise before it can consume Manga OCR."""
        if region.recognition_missing:
            return is_recovery_candidate(region)
        compact = "".join(region.source_text.split())
        if not compact:
            return False
        if region.detection_kind == "outlined":
            return (
                region.orientation == "vertical"
                and region.bbox.width * region.bbox.height >= 0.003
            )
        if len(compact) < 2:
            if not cls._single_japanese_character(compact):
                return False
            area = region.bbox.width * region.bbox.height
            if region.confidence >= 0.75 and area >= 0.0005:
                return True
            # A weaker, small character can be a fragment of a nearby column.
            # Keep it only with supporting geometry AND matching ink; grouping
            # below will join it to that reading rather than treating it alone.
            if region.confidence < 0.55 or area < 0.0001 or region.orientation != "vertical":
                return False
            style = cls._ink_style_signature(image, region.bbox)
            return any(
                other is not region and not other.recognition_missing
                and other.orientation == "vertical" and other.confidence >= 0.70
                and len("".join(other.source_text.split())) >= 2
                and cls._JAPANESE_TEXT.search(other.source_text)
                and cls._vertical_regions_are_neighbors(
                    region, other, style, cls._ink_style_signature(image, other.bbox)
                )
                for other in (neighbors or [])
            )
        if cls._JAPANESE_TEXT.search(compact):
            return True
        return len(compact) >= 2 and region.confidence >= 0.70

    @classmethod
    def _single_japanese_character(cls, text: str) -> bool:
        return len(text) == 1 and text.isalnum() and bool(cls._JAPANESE_TEXT.fullmatch(text))

    @classmethod
    def _readable_after_recovery(
        cls, regions: list[RecognizedRegion], image_size: tuple[int, int],
    ) -> list[RecognizedRegion]:
        readable = []
        for region in regions:
            if not region.recognition_missing:
                readable.append(region)
                continue
            for text, bbox in zip(region.source_segments, region.source_segment_bboxes):
                if text.strip():
                    readable.append(replace(
                        region, bbox=bbox, source_text=text, source_segments=(text,),
                        source_segment_bboxes=(bbox,), recognition_missing=False,
                        orientation=PaddleOcrExtractor._orientation(bbox, image_size),
                    ))
        return cls._japanese_reading_order(readable)

    @classmethod
    def _deduplicate_overlapping_regions(
        cls,
        regions: list[RecognizedRegion],
    ) -> list[RecognizedRegion]:
        """Keep the strongest of two readings of substantially the same pixels."""
        retained: list[RecognizedRegion] = []
        for candidate in sorted(regions, key=lambda item: (not item.recognition_missing, item.confidence), reverse=True):
            compact_candidate = "".join(candidate.source_text.split())
            duplicate = False
            for existing in retained:
                overlap = cls._overlap_over_smaller_area(
                    candidate.bbox, existing.bbox
                )
                if overlap < 0.72:
                    continue
                compact_existing = "".join(existing.source_text.split())
                similarity = SequenceMatcher(
                    None,
                    compact_candidate,
                    compact_existing,
                ).ratio()
                if (
                    overlap >= 0.90
                    or similarity >= 0.45
                    or compact_candidate in compact_existing
                    or compact_existing in compact_candidate
                ):
                    duplicate = True
                    break
            if not duplicate:
                retained.append(candidate)
        return sorted(retained, key=lambda item: (item.bbox.y, item.bbox.x))

    @staticmethod
    def _overlap_over_smaller_area(first: BoundingBox, second: BoundingBox) -> float:
        left = max(first.x, second.x)
        top = max(first.y, second.y)
        right = min(first.x + first.width, second.x + second.width)
        bottom = min(first.y + first.height, second.y + second.height)
        intersection = max(0.0, right - left) * max(0.0, bottom - top)
        smaller = min(first.width * first.height, second.width * second.height)
        return intersection / smaller if smaller > 0 else 0.0

    @staticmethod
    def _source_segment_bboxes(
        region: RecognizedRegion,
    ) -> tuple[BoundingBox, ...]:
        segment_count = len(region.source_segments or (region.source_text,))
        boxes = list(region.source_segment_bboxes)
        if not boxes:
            boxes = [region.bbox] * segment_count
        elif len(boxes) < segment_count:
            boxes.extend([region.bbox] * (segment_count - len(boxes)))
        return tuple(boxes[:segment_count])

    async def render_cached(
        self,
        image_bytes: bytes,
        result: TranslationResult,
    ) -> bytes | None:
        """Rebuild a raster artifact without repeating OCR or translation."""
        if self.renderer is None:
            return None
        try:
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("The cached source is not a supported image.") from exc
        rasterization = await asyncio.to_thread(
            self.renderer.render,
            image,
            result.regions,
        )
        result.regions = rasterization.regions
        result.rendered_image_available = True
        result._rendered_image_bytes = rasterization.image_bytes
        result.diagnostics.bubble_detection_ms = (
            rasterization.timings.bubble_detection_ms
        )
        result.diagnostics.text_mask_ms = rasterization.timings.text_mask_ms
        result.diagnostics.cleanup_ms = rasterization.timings.cleanup_ms
        result.diagnostics.typesetting_ms = rasterization.timings.typesetting_ms
        result.diagnostics.raster_encoding_ms = rasterization.timings.encoding_ms
        result.diagnostics.raster_total_ms = rasterization.timings.total_ms
        result.diagnostics.rendered_image_bytes = len(rasterization.image_bytes)
        return rasterization.image_bytes

    @classmethod
    def _group_vertical_text_blocks(
        cls,
        regions: list[RecognizedRegion],
        image: Image.Image | None = None,
    ) -> list[RecognizedRegion]:
        """Merge vertical columns only when their geometry and ink style agree."""
        vertical = [region for region in regions if region.orientation == "vertical"]
        styles = (
            [cls._ink_style_signature(image, region.bbox) for region in vertical]
            if image is not None
            else [None for _ in vertical]
        )
        grouped = [region for region in regions if region.orientation != "vertical"]
        unvisited = set(range(len(vertical)))

        while unvisited:
            root = min(unvisited)
            unvisited.remove(root)
            component_indices = [root]
            pending = [root]

            while pending:
                current = pending.pop()
                candidates = sorted(
                    unvisited,
                    key=lambda candidate: abs(
                        cls._horizontal_center(vertical[current])
                        - cls._horizontal_center(vertical[candidate])
                    ),
                )
                for candidate in candidates:
                    component = [vertical[index] for index in component_indices]
                    if not cls._vertical_regions_are_neighbors(
                        vertical[current],
                        vertical[candidate],
                        styles[current],
                        styles[candidate],
                    ) or not cls._vertical_component_can_include(
                        component,
                        vertical[candidate],
                    ):
                        continue
                    unvisited.remove(candidate)
                    component_indices.append(candidate)
                    pending.append(candidate)

            component = [vertical[index] for index in component_indices]
            grouped.append(
                component[0]
                if len(component) == 1
                else cls._merge_vertical_block(component)
            )

        return grouped

    @classmethod
    def _vertical_component_can_include(
        cls,
        component: list[RecognizedRegion],
        candidate: RecognizedRegion,
    ) -> bool:
        regions = [*component, candidate]
        left = min(region.bbox.x for region in regions)
        right = max(region.bbox.x + region.bbox.width for region in regions)
        return right - left <= cls.MAX_MERGED_VERTICAL_BLOCK_WIDTH

    @staticmethod
    def _vertical_regions_are_neighbors(
        first: RecognizedRegion,
        second: RecognizedRegion,
        first_style: _InkStyleSignature | None = None,
        second_style: _InkStyleSignature | None = None,
    ) -> bool:
        first_right = first.bbox.x + first.bbox.width
        second_right = second.bbox.x + second.bbox.width
        first_bottom = first.bbox.y + first.bbox.height
        second_bottom = second.bbox.y + second.bbox.height

        horizontal_overlap = min(first_right, second_right) - max(
            first.bbox.x, second.bbox.x
        )
        vertical_overlap = min(first_bottom, second_bottom) - max(
            first.bbox.y, second.bbox.y
        )

        # Split OCR fragments from the same vertical column can be stacked.
        if horizontal_overlap >= min(first.bbox.width, second.bbox.width) * 0.5:
            vertical_gap = max(
                0.0,
                max(first.bbox.y, second.bbox.y)
                - min(first_bottom, second_bottom),
            )
            if first_style is None and second_style is None:
                max_vertical_gap = min(
                    0.04,
                    max(0.015, min(first.bbox.height, second.bbox.height) * 0.35),
                )
                return vertical_gap <= max_vertical_gap
            return vertical_gap <= 0.02 and bool(
                first_style
                and second_style
                and first_style.agrees_with(second_style)
            )

        overlap_ratio = vertical_overlap / min(
            first.bbox.height, second.bbox.height
        )
        if overlap_ratio < 0.45:
            return False

        horizontal_gap = max(
            0.0,
            max(first.bbox.x, second.bbox.x) - min(first_right, second_right),
        )
        max_horizontal_gap = min(
            0.035,
            max(0.012, min(first.bbox.width, second.bbox.width) * 0.75),
        )
        if first_style is None and second_style is None:
            return horizontal_gap <= max_horizontal_gap
        return horizontal_gap <= max_horizontal_gap and bool(
            first_style
            and second_style
            and first_style.agrees_with(second_style)
        )

    @classmethod
    def _ink_style_signature(
        cls,
        image: Image.Image | None,
        box: BoundingBox,
    ) -> _InkStyleSignature:
        """Describe the outline surrounding light glyph cores in HSV space.

        The first component represents a dark/black outline and the remaining
        six components are hue buckets for colored outlines. A dark-text
        fallback keeps ordinary black-on-white narration columns mergeable.
        """
        uncertain = _InkStyleSignature((0.0,) * 7, 0.0)
        if image is None or np is None:
            return uncertain
        width, height = image.size
        pad = max(2, round(min(width, height) * 0.004))
        left = max(0, math.floor(box.x * width) - pad)
        top = max(0, math.floor(box.y * height) - pad)
        right = min(width, math.ceil((box.x + box.width) * width) + pad)
        bottom = min(height, math.ceil((box.y + box.height) * height) + pad)
        if right <= left or bottom <= top:
            return uncertain

        rgb = np.asarray(image.crop((left, top, right, bottom)).convert("RGB"), dtype="float32") / 255.0
        maximum = rgb.max(axis=2)
        minimum = rgb.min(axis=2)
        delta = maximum - minimum
        saturation = np.divide(delta, maximum, out=np.zeros_like(delta), where=maximum > 0)
        hue = np.zeros_like(maximum)
        nonzero = delta > 1e-5
        red = (maximum == rgb[..., 0]) & nonzero
        green = (maximum == rgb[..., 1]) & nonzero
        blue = (maximum == rgb[..., 2]) & nonzero
        red_hue = np.divide(rgb[..., 1] - rgb[..., 2], delta, out=np.zeros_like(delta), where=nonzero)
        green_hue = np.divide(rgb[..., 2] - rgb[..., 0], delta, out=np.zeros_like(delta), where=nonzero)
        blue_hue = np.divide(rgb[..., 0] - rgb[..., 1], delta, out=np.zeros_like(delta), where=nonzero)
        hue[red] = red_hue[red] % 6
        hue[green] = green_hue[green] + 2
        hue[blue] = blue_hue[blue] + 4
        hue /= 6.0

        light_core = (maximum >= 0.72) & (saturation <= 0.34)
        radius = max(3, min(9, (round(min(rgb.shape[:2]) * 0.035) * 2 + 1)))
        if radius % 2 == 0:
            radius += 1
        dilated = np.asarray(
            Image.fromarray(light_core.astype("uint8") * 255, mode="L").filter(
                ImageFilter.MaxFilter(radius)
            )
        ) > 0
        ring = dilated & ~light_core
        outline = ring & ((maximum <= 0.58) | (saturation >= 0.34))
        area = maximum.size
        outline_count = int(np.count_nonzero(outline))

        # Black glyphs on a pale container do not have white cores. They still
        # receive a confident dark signature, allowing neighboring columns in
        # the same narration panel to merge.
        if outline_count < max(10, round(area * 0.006)):
            dark = maximum <= min(0.48, float(np.percentile(maximum, 22)))
            dark_count = int(np.count_nonzero(dark))
            if dark_count < max(10, round(area * 0.012)):
                return uncertain
            confidence = min(1.0, dark_count / max(1.0, area * 0.06))
            return _InkStyleSignature((1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0), confidence)

        values = [float(np.count_nonzero(outline & (maximum < 0.34)))]
        colored = outline & (saturation >= 0.34) & (maximum >= 0.22)
        for bucket in range(6):
            values.append(
                float(
                    np.count_nonzero(
                        colored & (hue >= bucket / 6) & (hue < (bucket + 1) / 6)
                    )
                )
            )
        total = sum(values)
        if total <= 0:
            return uncertain
        vector = tuple(value / total for value in values)
        core_count = int(np.count_nonzero(light_core))
        evidence = min(core_count / max(1.0, area * 0.08), outline_count / max(1.0, area * 0.04))
        concentration = max(vector)
        return _InkStyleSignature(vector, min(1.0, evidence) * concentration)

    @classmethod
    def _merge_vertical_block(
        cls,
        regions: list[RecognizedRegion],
    ) -> RecognizedRegion:
        ordered = cls._vertical_block_reading_order(regions)
        segments = tuple(
            segment
            for region in ordered
            for segment in (region.source_segments or (region.source_text,))
        )
        segment_bboxes = tuple(
            segment_bbox
            for region in ordered
            for segment_bbox in cls._source_segment_bboxes(region)
        )
        left = min(region.bbox.x for region in regions)
        top = min(region.bbox.y for region in regions)
        right = min(
            1.0,
            max(region.bbox.x + region.bbox.width for region in regions),
        )
        bottom = min(
            1.0,
            max(region.bbox.y + region.bbox.height for region in regions),
        )
        weights = [max(1, len(region.source_text)) for region in ordered]
        confidence = sum(
            region.confidence * weight
            for region, weight in zip(ordered, weights, strict=True)
        ) / sum(weights)
        return RecognizedRegion(
            bbox=BoundingBox(
                x=left,
                y=top,
                width=right - left,
                height=bottom - top,
            ),
            source_text="\n".join(segments),
            source_segments=segments,
            source_segment_bboxes=segment_bboxes,
            confidence=confidence,
            orientation="vertical",
            recognition_missing=any(region.recognition_missing for region in regions),
            detection_kind=(
                "outlined"
                if any(region.detection_kind == "outlined" for region in regions)
                else "paddle"
            ),
        )

    @classmethod
    def _vertical_block_reading_order(
        cls,
        regions: list[RecognizedRegion],
    ) -> list[RecognizedRegion]:
        columns: list[list[RecognizedRegion]] = []
        for region in sorted(regions, key=cls._horizontal_center, reverse=True):
            column = next(
                (
                    existing
                    for existing in columns
                    if any(
                        cls._same_vertical_column(region, member)
                        for member in existing
                    )
                ),
                None,
            )
            if column is None:
                columns.append([region])
            else:
                column.append(region)

        columns.sort(
            key=lambda column: sum(cls._horizontal_center(item) for item in column)
            / len(column),
            reverse=True,
        )
        return [
            region
            for column in columns
            for region in sorted(column, key=lambda item: item.bbox.y)
        ]

    @staticmethod
    def _same_vertical_column(
        first: RecognizedRegion,
        second: RecognizedRegion,
    ) -> bool:
        overlap = min(
            first.bbox.x + first.bbox.width,
            second.bbox.x + second.bbox.width,
        ) - max(first.bbox.x, second.bbox.x)
        if overlap >= min(first.bbox.width, second.bbox.width) * 0.5:
            return True
        center_distance = abs(
            TranslationPipeline._horizontal_center(first)
            - TranslationPipeline._horizontal_center(second)
        )
        return center_distance <= max(first.bbox.width, second.bbox.width) * 0.35

    @staticmethod
    def _horizontal_center(region: RecognizedRegion) -> float:
        return region.bbox.x + region.bbox.width / 2

    @classmethod
    def _overlay_bbox(cls, region: RecognizedRegion) -> BoundingBox:
        source = region.bbox
        if region.orientation != "vertical":
            return source.model_copy()

        target_width = max(
            source.width,
            min(
                cls.MAX_VERTICAL_OVERLAY_WIDTH,
                source.height * cls.VERTICAL_OVERLAY_ASPECT_RATIO,
            ),
        )
        target_width = min(1.0, target_width)
        centered_left = source.x + source.width / 2 - target_width / 2
        left = min(max(0.0, centered_left), 1.0 - target_width)
        return BoundingBox(
            x=left,
            y=source.y,
            width=target_width,
            height=source.height,
        )

    @staticmethod
    def _japanese_reading_order(regions: list[RecognizedRegion]) -> list[RecognizedRegion]:
        rows: dict[int, list[RecognizedRegion]] = {}
        for region in regions:
            rows.setdefault(round(region.bbox.y / 0.12), []).append(region)

        ordered: list[RecognizedRegion] = []
        for row_number in sorted(rows):
            ordered.extend(TranslationPipeline._order_row(rows[row_number]))
        return ordered

    @staticmethod
    def _order_row(regions: list[RecognizedRegion]) -> list[RecognizedRegion]:
        """Order manga bubbles right-to-left but adjacent line fragments left-to-right."""
        clusters: list[list[RecognizedRegion]] = []
        for region in sorted(regions, key=lambda item: item.bbox.x):
            if clusters and TranslationPipeline._are_horizontal_neighbors(
                clusters[-1][-1], region
            ):
                clusters[-1].append(region)
            else:
                clusters.append([region])

        clusters.sort(
            key=lambda cluster: max(item.bbox.x + item.bbox.width for item in cluster),
            reverse=True,
        )
        return [region for cluster in clusters for region in cluster]

    @staticmethod
    def _are_horizontal_neighbors(
        left: RecognizedRegion,
        right: RecognizedRegion,
    ) -> bool:
        if left.orientation == "vertical" or right.orientation == "vertical":
            return False

        left_bottom = left.bbox.y + left.bbox.height
        right_bottom = right.bbox.y + right.bbox.height
        overlap = min(left_bottom, right_bottom) - max(left.bbox.y, right.bbox.y)
        if overlap < min(left.bbox.height, right.bbox.height) * 0.5:
            return False

        gap = right.bbox.x - (left.bbox.x + left.bbox.width)
        max_gap = max(0.02, min(left.bbox.width, right.bbox.width) * 0.2)
        return gap <= max_gap
