from __future__ import annotations

from io import BytesIO
from time import perf_counter
from typing import Awaitable, Callable

from PIL import Image, UnidentifiedImageError

from .models import JobStage, PerformanceDiagnostics, TextRegion, TranslationResult
from .ocr import MockTextExtractor, RecognizedRegion, TextExtractor
from .translators import MockTranslator, Translator


ProgressCallback = Callable[[JobStage, str, float, dict | None], Awaitable[None]]


class TranslationPipeline:
    def __init__(
        self,
        extractor: TextExtractor | None = None,
        translator: Translator | None = None,
    ) -> None:
        self.extractor = extractor or MockTextExtractor()
        self.translator = translator or MockTranslator()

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

        await on_progress(JobStage.DETECTING, "Detecting manga text regions", 0.15, None)
        extraction = await self.extractor.extract(image)
        regions = extraction.regions
        ordered = self._japanese_reading_order(regions)

        await on_progress(
            JobStage.RECOGNIZING,
            f"Recognized {len(ordered)} text region(s)",
            0.45,
            {
                "region_count": len(ordered),
                "ocr_timings_ms": {
                    "model_load": extraction.timings.model_load_ms,
                    "detection": extraction.timings.detection_ms,
                    "recognition": extraction.timings.recognition_ms,
                    "other": extraction.timings.other_ms,
                    "total": extraction.timings.total_ms,
                },
                "recognized_text": [
                    {
                        "text": region.source_text,
                        "confidence": region.confidence,
                        "orientation": region.orientation,
                    }
                    for region in ordered
                ],
            },
        )
        source_text = [region.source_text for region in ordered]

        await on_progress(JobStage.TRANSLATING, "Translating with page context", 0.65, None)
        translation = await self.translator.translate(source_text)
        if len(translation.texts) != len(ordered):
            raise ValueError("Translator returned a different number of regions.")

        await on_progress(
            JobStage.INPAINTING,
            "Preparing non-destructive client overlays",
            0.85,
            {"mode": "dom-overlay"},
        )

        result_regions = [
            TextRegion(
                id=f"region-{index + 1}",
                bbox=region.bbox,
                source_text=region.source_text,
                translated_text=translated,
                confidence=region.confidence,
                orientation=region.orientation,
            )
            for index, (region, translated) in enumerate(
                zip(ordered, translation.texts, strict=True)
            )
        ]
        diagnostics = PerformanceDiagnostics(
            image_download_ms=image_download_ms,
            image_decode_ms=image_decode_ms,
            ocr_model_load_ms=extraction.timings.model_load_ms,
            ocr_detection_ms=extraction.timings.detection_ms,
            ocr_recognition_ms=extraction.timings.recognition_ms,
            ocr_other_ms=extraction.timings.other_ms,
            ocr_total_ms=extraction.timings.total_ms,
            translation_total_ms=translation.timings.total_ms,
            ollama_total_ms=translation.timings.ollama_total_ms,
            ollama_model_load_ms=translation.timings.model_load_ms,
            ollama_prompt_eval_ms=translation.timings.prompt_eval_ms,
            ollama_eval_ms=translation.timings.eval_ms,
            backend_pipeline_ms=(perf_counter() - pipeline_started) * 1000,
        )
        return TranslationResult(
            image_width=image.width,
            image_height=image.height,
            source_url=source_url,
            regions=result_regions,
            diagnostics=diagnostics,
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
