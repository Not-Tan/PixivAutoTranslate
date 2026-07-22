import unittest
from io import BytesIO

from PIL import Image

from pixiv_translate.models import BoundingBox, JobStage
from pixiv_translate.ocr import (
    OcrExtraction,
    OcrTimings,
    PaddleOcrExtractor,
    RecognizedRegion,
)
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.translators import TranslationOutput, TranslationTimings


class TranslationPipelineTest(unittest.IsolatedAsyncioTestCase):
    async def test_mock_pipeline_returns_normalized_overlay(self) -> None:
        image_file = BytesIO()
        Image.new("RGB", (640, 960), "white").save(image_file, format="PNG")
        events = []

        async def progress(stage, message, value, payload):
            events.append((stage, value))

        result = await TranslationPipeline().process(
            image_file.getvalue(),
            "https://i.pximg.net/example.png",
            progress,
        )

        self.assertEqual((result.image_width, result.image_height), (640, 960))
        self.assertEqual(len(result.regions), 1)
        self.assertEqual(result.regions[0].source_text, "\u30c7\u30e2\u30c6\u30ad\u30b9\u30c8")
        self.assertIsNotNone(result.diagnostics.backend_pipeline_ms)
        self.assertEqual(result.diagnostics.ocr_detection_ms, None)
        self.assertLessEqual(result.regions[0].bbox.x + result.regions[0].bbox.width, 1)
        self.assertEqual(
            [stage for stage, _ in events],
            [
                JobStage.DETECTING,
                JobStage.RECOGNIZING,
                JobStage.TRANSLATING,
                JobStage.INPAINTING,
            ],
        )

    async def test_pipeline_sorts_regions_right_to_left_before_translation(self) -> None:
        class Extractor:
            async def extract(self, image):
                return OcrExtraction(
                    regions=[
                        RecognizedRegion(
                            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.3),
                            source_text="left",
                            confidence=0.8,
                            orientation="vertical",
                        ),
                        RecognizedRegion(
                            bbox=BoundingBox(x=0.8, y=0.1, width=0.1, height=0.3),
                            source_text="right",
                            confidence=0.9,
                            orientation="vertical",
                        ),
                    ],
                    timings=OcrTimings(
                        model_load_ms=10,
                        detection_ms=20,
                        recognition_ms=30,
                        other_ms=5,
                        total_ms=65,
                    ),
                )

        class EchoTranslator:
            async def translate(self, ordered_text):
                return TranslationOutput(
                    texts=[f"translated:{text}" for text in ordered_text],
                    timings=TranslationTimings(
                        total_ms=40,
                        ollama_total_ms=39,
                        model_load_ms=3,
                        prompt_eval_ms=4,
                        eval_ms=32,
                    ),
                )

        image_file = BytesIO()
        Image.new("RGB", (100, 100), "white").save(image_file, format="PNG")

        async def progress(*_args):
            pass

        result = await TranslationPipeline(Extractor(), EchoTranslator()).process(
            image_file.getvalue(), None, progress, image_download_ms=12.5
        )
        self.assertEqual([region.source_text for region in result.regions], ["right", "left"])
        self.assertEqual(result.diagnostics.image_download_ms, 12.5)
        self.assertEqual(result.diagnostics.ocr_detection_ms, 20)
        self.assertEqual(result.diagnostics.ocr_recognition_ms, 30)
        self.assertEqual(result.diagnostics.ollama_model_load_ms, 3)

    def test_pipeline_keeps_adjacent_horizontal_fragments_left_to_right(self) -> None:
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.72, y=0.1, width=0.18, height=0.12),
                source_text="right bubble",
                confidence=0.9,
                orientation="horizontal",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.1, y=0.1, width=0.12, height=0.12),
                source_text="first fragment",
                confidence=0.9,
                orientation="unknown",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.23, y=0.1, width=0.22, height=0.12),
                source_text="second fragment",
                confidence=0.9,
                orientation="horizontal",
            ),
        ]

        ordered = TranslationPipeline._japanese_reading_order(regions)

        self.assertEqual(
            [region.source_text for region in ordered],
            ["right bubble", "first fragment", "second fragment"],
        )

    def test_paddle_payload_is_normalized_without_loading_models(self) -> None:
        regions = PaddleOcrExtractor.parse_payloads(
            [
                {
                    "res": {
                        "rec_texts": ["right", "left", ""],
                        "rec_scores": [0.95, 0.75, 0.2],
                        "rec_boxes": [[80, 10, 98, 70], [5, 12, 40, 28], [1, 1, 2, 2]],
                    }
                }
            ],
            (100, 100),
        )
        self.assertEqual([region.source_text for region in regions], ["right", "left"])
        self.assertEqual(regions[0].orientation, "vertical")
        self.assertEqual(regions[1].orientation, "horizontal")
        for region in regions:
            self.assertLessEqual(region.bbox.x + region.bbox.width, 1)
            self.assertLessEqual(region.bbox.y + region.bbox.height, 1)


if __name__ == "__main__":
    unittest.main()
