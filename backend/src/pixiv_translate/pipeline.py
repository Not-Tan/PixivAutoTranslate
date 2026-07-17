from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from typing import Awaitable, Callable, Protocol

from PIL import Image, UnidentifiedImageError

from .models import BoundingBox, JobStage, TextRegion, TranslationResult


ProgressCallback = Callable[[JobStage, str, float, dict | None], Awaitable[None]]


@dataclass(frozen=True)
class DetectedRegion:
    bbox: BoundingBox
    confidence: float
    orientation: str = "unknown"


class Detector(Protocol):
    async def detect(self, image: Image.Image) -> list[DetectedRegion]: ...


class Recognizer(Protocol):
    async def recognize(self, image: Image.Image, region: DetectedRegion) -> str: ...


class Translator(Protocol):
    async def translate(self, ordered_text: list[str]) -> list[str]: ...


class MockDetector:
    """Returns one visible demo region while the real detector is not configured."""

    async def detect(self, image: Image.Image) -> list[DetectedRegion]:
        return [
            DetectedRegion(
                bbox=BoundingBox(x=0.18, y=0.16, width=0.64, height=0.20),
                confidence=0.99,
                orientation="vertical",
            )
        ]


class MockRecognizer:
    async def recognize(self, image: Image.Image, region: DetectedRegion) -> str:
        return "デモテキスト"


class MockTranslator:
    async def translate(self, ordered_text: list[str]) -> list[str]:
        return ["Demo translation - connect a real OCR and LLM adapter" for _ in ordered_text]


class TranslationPipeline:
    def __init__(
        self,
        detector: Detector | None = None,
        recognizer: Recognizer | None = None,
        translator: Translator | None = None,
    ) -> None:
        self.detector = detector or MockDetector()
        self.recognizer = recognizer or MockRecognizer()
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
        regions = await self.detector.detect(image)
        ordered = self._japanese_reading_order(regions)

        await on_progress(
            JobStage.RECOGNIZING,
            f"Recognizing {len(ordered)} text region(s)",
            0.40,
            {"region_count": len(ordered)},
        )
        source_text = [await self.recognizer.recognize(image, region) for region in ordered]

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
                source_text=source,
                translated_text=translated,
                confidence=region.confidence,
                orientation=region.orientation,
            )
            for index, (region, source, translated) in enumerate(
                zip(ordered, source_text, translated_text, strict=True)
            )
        ]
        return TranslationResult(
            image_width=image.width,
            image_height=image.height,
            source_url=source_url,
            regions=result_regions,
        )

    @staticmethod
    def _japanese_reading_order(regions: list[DetectedRegion]) -> list[DetectedRegion]:
        # Coarse row grouping, followed by right-to-left ordering within a row.
        return sorted(regions, key=lambda region: (round(region.bbox.y / 0.12), -region.bbox.x))

