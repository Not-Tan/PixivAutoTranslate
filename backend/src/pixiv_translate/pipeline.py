from __future__ import annotations

from io import BytesIO
from typing import Awaitable, Callable

from PIL import Image, UnidentifiedImageError

from .models import JobStage, TextRegion, TranslationResult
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
    ) -> TranslationResult:
        try:
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("The submitted body is not a supported image.") from exc

        await on_progress(JobStage.DETECTING, "Detecting manga text regions", 0.15, None)
        regions = await self.extractor.extract(image)
        ordered = self._japanese_reading_order(regions)

        await on_progress(
            JobStage.RECOGNIZING,
            f"Recognized {len(ordered)} text region(s)",
            0.45,
            {"region_count": len(ordered)},
        )
        source_text = [region.source_text for region in ordered]

        await on_progress(JobStage.TRANSLATING, "Translating with page context", 0.65, None)
        translated_text = await self.translator.translate(source_text)
        if len(translated_text) != len(ordered):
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
                zip(ordered, translated_text, strict=True)
            )
        ]
        return TranslationResult(
            image_width=image.width,
            image_height=image.height,
            source_url=source_url,
            regions=result_regions,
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
