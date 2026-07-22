import unittest

from PIL import Image

from pixiv_translate.glossary import GlossaryEntry, TranslationGlossary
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
    async def test_clean_vertical_japanese_skips_while_weak_or_corrupt_blocks_refine(self) -> None:
        model = FakeMangaOcr(["スバルを探しています", "魔力が弱くなった"])
        refiner = MangaOcrRefiner(
            confidence_threshold=0.78,
            max_blocks_per_page=2,
        )
        refiner._model = model
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
                source_text="魔力がもうかなり消耗しています",
                confidence=0.95,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.3, y=0.2, width=0.3, height=0.1),
                source_text="魔力が弱くなた",
                confidence=0.5,
                orientation="horizontal",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.3, y=0.5, width=0.3, height=0.1),
                source_text="スバルを探していまずab7",
                confidence=0.54,
                orientation="vertical",
            ),
        ]

        result = await refiner.refine(Image.new("RGB", (200, 300), "white"), regions)

        self.assertEqual(
            [region.source_text for region in result.regions],
            ["魔力がもうかなり消耗しています", "魔力が弱くなった", "スバルを探しています"],
        )
        self.assertEqual(
            [region.recognition_provider for region in result.regions],
            ["paddleocr", "mangaocr", "mangaocr"],
        )
        self.assertEqual(result.timings.selected_blocks, 2)
        self.assertEqual(result.timings.refined_blocks, 2)
        self.assertEqual(len(model.crops), 2)

    async def test_non_japanese_model_output_falls_back_to_paddle(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["hallucinated english"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
            source_text="Paddle source",
            confidence=0.9,
            orientation="vertical",
        )
        result = await refiner.refine(Image.new("RGB", (200, 300), "white"), [original])
        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.fallback_blocks, 1)

    async def test_default_verification_can_check_four_suspicious_blocks(self) -> None:
        model = FakeMangaOcr(["スバルを探しています", "魔力が弱くなった"])
        refiner = MangaOcrRefiner()
        refiner._model = model
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.05 + index * 0.2, y=0.1, width=0.1, height=0.4),
                source_text=text,
                confidence=confidence,
                orientation="vertical",
                detection_kind="outlined" if text == "?" else "paddle",
            )
            for index, (text, confidence) in enumerate(
                (("?", 0.85), ("魔力が弱くなたab", 0.5))
            )
        ]

        result = await refiner.refine(Image.new("RGB", (300, 400), "white"), regions)

        self.assertEqual(result.timings.selected_blocks, 2)
        self.assertEqual(len(model.crops), 2)
        self.assertEqual(result.regions[0].recognition_provider, "mangaocr")
        self.assertEqual(result.regions[1].recognition_provider, "mangaocr")

    async def test_isolated_ascii_corruption_triggers_verification_and_can_be_removed(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["今夜はこの先にあるワシの小屋で休むといい"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.05, y=0.05, width=0.25, height=0.7),
            source_text="今夜はこの先にあるDの小屋で休むといa",
            confidence=0.94,
            orientation="vertical",
        )

        result = await refiner.refine(Image.new("RGB", (400, 700), "white"), [original])

        self.assertIn("embedded_latin_or_digit", refiner.verification_reasons(original))
        self.assertEqual(result.regions[0].source_text, "今夜はこの先にあるワシの小屋で休むといい")
        self.assertEqual(result.regions[0].recognition_provider, "mangaocr")

    async def test_glossary_near_match_verifies_and_restores_subaru(self) -> None:
        glossary = TranslationGlossary([GlossaryEntry("スバル", "Subaru")])
        refiner = MangaOcrRefiner(glossary=glossary)
        refiner._model = FakeMangaOcr(["スバルも私を探してるだろうし"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.05, y=0.3, width=0.2, height=0.6),
            source_text="スベルも私を探してるだろうし",
            confidence=0.96,
            orientation="vertical",
        )

        result = await refiner.refine(Image.new("RGB", (400, 700), "white"), [original])

        self.assertIn("glossary_near_match", refiner.verification_reasons(original))
        self.assertEqual(result.regions[0].source_text, "スバルも私を探してるだろうし")
        self.assertEqual(result.regions[0].recognition_provider, "mangaocr")

    async def test_large_missing_text_placeholder_outranks_tiny_digit_noise(self) -> None:
        model = FakeMangaOcr(["スバルを探しています"])
        refiner = MangaOcrRefiner()
        refiner._model = model
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.1, y=0.92, width=0.01, height=0.01),
                source_text="4",
                confidence=0.18,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.03, y=0.44, width=0.2, height=0.54),
                source_text="?",
                confidence=0.85,
                orientation="vertical",
                detection_kind="outlined",
            ),
        ]

        result = await refiner.refine(Image.new("RGB", (480, 700), "white"), regions)

        self.assertEqual(result.timings.selected_blocks, 1)
        self.assertEqual(result.timings.refined_blocks, 1)
        self.assertEqual(result.regions[0].source_text, "4")
        self.assertEqual(result.regions[1].source_text, "スバルを探しています")

    async def test_low_confidence_non_japanese_source_cannot_be_replaced(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["心理学一"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.3, height=0.6),
            source_text="Mmp",
            confidence=0.41,
            orientation="vertical",
        )
        result = await refiner.refine(Image.new("RGB", (200, 300), "white"), [original])
        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.refined_blocks, 0)

    async def test_short_mixed_script_name_can_refine_to_emilia(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["エミリア"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.72, y=0.05, width=0.12, height=0.35),
            source_text="Hッリア",
            confidence=0.7,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (300, 500), "white"), [original]
        )

        self.assertEqual(result.regions[0].source_text, "エミリア")
        self.assertEqual(result.regions[0].recognition_provider, "mangaocr")

    async def test_disagreeing_or_implausibly_long_manga_text_is_rejected(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["まったく異なる長すぎる文章です"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.18, height=0.5),
            source_text="エミリアH",
            confidence=0.7,
            orientation="vertical",
        )

        result = await refiner.refine(
            Image.new("RGB", (300, 500), "white"), [original]
        )

        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.fallback_blocks, 1)

    async def test_tiny_detection_cannot_be_promoted_by_manga_ocr(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._model = FakeMangaOcr(["人間"])
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.01, height=0.01),
            source_text="O",
            confidence=0.95,
            orientation="vertical",
        )
        result = await refiner.refine(Image.new("RGB", (200, 300), "white"), [original])
        self.assertEqual(result.regions, [original])

    async def test_strong_clean_japanese_is_not_refined_merely_for_being_vertical(self) -> None:
        model = FakeMangaOcr(["unused"])
        refiner = MangaOcrRefiner()
        refiner._model = model
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
            source_text="希少な亜人種でございます",
            confidence=0.9,
            orientation="vertical",
        )
        result = await refiner.refine(Image.new("RGB", (200, 300), "white"), [original])
        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.selected_blocks, 0)
        self.assertEqual(model.crops, [])

    async def test_missing_model_falls_back_without_failing_the_job(self) -> None:
        refiner = MangaOcrRefiner()
        refiner._load_error = "model unavailable"
        original = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.6),
            source_text="Paddle source",
            confidence=0.9,
            orientation="vertical",
        )
        result = await refiner.refine(Image.new("RGB", (200, 300), "white"), [original])
        self.assertEqual(result.regions, [original])
        self.assertEqual(result.timings.fallback_blocks, 1)
        self.assertIn("model unavailable", result.timings.error)


if __name__ == "__main__":
    unittest.main()
