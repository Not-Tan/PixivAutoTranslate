import unittest
from io import BytesIO

from PIL import Image

from pixiv_translate.models import JobStage
from pixiv_translate.pipeline import TranslationPipeline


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
        self.assertEqual(result.regions[0].source_text, "デモテキスト")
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


if __name__ == "__main__":
    unittest.main()
