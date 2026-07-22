import unittest

from PIL import Image

from pixiv_translate.models import BoundingBox
from pixiv_translate.ocr import RecognizedRegion
from pixiv_translate.refiners import MangaOcrRefiner


class FakeMangaOcr:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.crops = []

    def __call__(self, image):
        self.crops.append(image.copy())
        return next(self.outputs)


class MangaOcrRefinerTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_vertical_or_low_confidence_blocks_are_refined(self) -> None:
        model = FakeMangaOcr(["縦書き改善", "低信頼改善"])
        refiner = MangaOcrRefiner(confidence_threshold=0.78)
        refiner._model = model
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
                source_text="Paddle vertical",
                confidence=0.95,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.3, y=0.2, width=0.3, height=0.1),
                source_text="Paddle uncertain",
                confidence=0.5,
                orientation="horizontal",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.3, y=0.5, width=0.3, height=0.1),
                source_text="Paddle certain",
                confidence=0.95,
                orientation="horizontal",
            ),
        ]

        result = await refiner.refine(
            Image.new("RGB", (200, 300), "white"), regions
        )

        self.assertEqual(
            [region.source_text for region in result.regions],
            ["縦書き改善", "低信頼改善", "Paddle certain"],
        )
        self.assertEqual(
            [region.recognition_provider for region in result.regions],
            ["mangaocr", "mangaocr", "paddleocr"],
        )
        self.assertEqual(result.regions[0].source_segments, ("Paddle vertical",))
        self.assertEqual(result.timings.selected_blocks, 2)
        self.assertEqual(result.timings.refined_blocks, 2)
        self.assertEqual(result.timings.fallback_blocks, 0)
        self.assertEqual(len(model.crops), 2)
        self.assertGreater(model.crops[0].height, model.crops[0].width)

    async def test_non_japanese_model_output_falls_back_to_paddle(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["hallucinated english"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
            source_text="Paddle source",
            confidence=0.9,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (200, 300), "white"), [original]
        )

        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.refined_blocks, 0)
        self.assertEqual(result.timings.fallback_blocks, 1)

    async def test_low_confidence_non_japanese_source_cannot_be_replaced(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["\u5fc3\u7406\u5b66\u4e00"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.3, height=0.6),
            source_text="Mmp",
            confidence=0.41,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (200, 300), "white"), [original]
        )

        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.refined_blocks, 0)
        self.assertEqual(result.timings.fallback_blocks, 1)

    async def test_tiny_detection_cannot_be_promoted_by_manga_ocr(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["\u4eba\u9593"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.01, height=0.01),
            source_text="O",
            confidence=0.95,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (200, 300), "white"), [original]
        )

        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.refined_blocks, 0)

    async def test_disagreeing_result_does_not_replace_strong_japanese(self) -> None:
        refiner = MangaOcrRefiner(confidence_threshold=0.78)
        refiner._model = FakeMangaOcr(["\u5c06\u5c11\u5973\u4e9c\u4eba\u7a2e\u3067\u3059"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
            source_text="\u5e0c\u5c11\u306a\u4e9c\u4eba\u7a2e\u3067\u3059",
            confidence=0.9,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (200, 300), "white"), [original]
        )

        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.refined_blocks, 0)
        self.assertEqual(result.timings.fallback_blocks, 1)

    async def test_missing_model_falls_back_without_failing_the_job(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._load_error = "model unavailable"
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
            source_text="Paddle source",
            confidence=0.9,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (200, 300), "white"), [original]
        )

        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.fallback_blocks, 1)
        self.assertIn("model unavailable", result.timings.error)


if __name__ == "__main__":
    unittest.main()
