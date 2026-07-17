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
        # Coarse row grouping, followed by right-to-left ordering within a row.
        return sorted(regions, key=lambda region: (round(region.bbox.y / 0.12), -region.bbox.x))

