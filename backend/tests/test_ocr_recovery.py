import unittest
from dataclasses import replace
from io import BytesIO
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw
from pydantic import TypeAdapter

from pixiv_translate.models import BoundingBox
from pixiv_translate.ocr import DetectedRegion, OcrExtraction, OcrTimings, PaddleOcrExtractor, RecognizedRegion
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.refiners import MangaOcrRefiner
from pixiv_translate.stage_cache import StageCache


class FakeManga:
    def __init__(self, text):
        self.text, self.crops = text, []

    def __call__(self, crop):
        self.crops.append(crop)
        return self.text


def blank_region(confidence=0.95):
    box = BoundingBox(x=0.1, y=0.1, width=0.05, height=0.3)
    return PaddleOcrExtractor.parse_recognition_payloads(
        [{"rec_text": "", "rec_score": 0}], [DetectedRegion(box, confidence)], (1000, 2000)
    )[0]


class PixelOrientationTest(unittest.TestCase):
    def test_same_normalized_box_has_different_pixel_orientation(self):
        box = BoundingBox(x=0.1, y=0.1, width=0.05, height=0.05)
        for size, expected in [((1000, 2000), "vertical"), ((2000, 1000), "horizontal"), ((1000, 1000), "unknown")]:
            with self.subTest(size=size):
                self.assertEqual(PaddleOcrExtractor._orientation(box, size), expected)
                crop = PaddleOcrExtractor._crop_region(Image.new("RGB", size), box)
                self.assertGreaterEqual(crop.width, crop.height)
                result = PaddleOcrExtractor.parse_recognition_payloads(
                    [{"rec_text": "日本語", "rec_score": .9}], [DetectedRegion(box, .95)], size
                )
                self.assertEqual(result[0].orientation, expected)

    def test_legacy_parser_uses_pixel_dimensions(self):
        result = PaddleOcrExtractor.parse_payloads(
            [{"rec_texts": ["日本語"], "rec_scores": [.9], "rec_boxes": [[100, 100, 150, 200]]}], (1000, 2000)
        )
        self.assertEqual(result[0].orientation, "vertical")

    def test_detection_downscales_but_recognition_reads_original_pixels(self):
        class Detector:
            def predict(self, input, **kwargs):
                self.shape = input.shape
                return [{"dt_polys": [[[100, 100], [200, 100], [200, 400], [100, 400]]], "dt_scores": [.95]}]

        class Recognizer:
            def predict(self, input, **kwargs):
                self.shape = input[0].shape
                return [{"rec_text": "日本語", "rec_score": .9}]

        extractor = PaddleOcrExtractor(detection_max_side=1000)
        extractor.SPARSE_DETECTION_LIMIT = 0
        extractor._detector, extractor._recognizer = Detector(), Recognizer()
        result = extractor._extract_sync(Image.new("RGB", (2000, 4000), "white"))
        self.assertEqual(extractor._detector.shape[:2], (1000, 500))
        # The 100x300 detector box should produce a ~400x1200 original crop,
        # rotated for Paddle's line recognizer, not a 100x300 resized crop.
        self.assertGreater(extractor._recognizer.shape[0], 390)
        self.assertGreater(extractor._recognizer.shape[1], 1190)
        self.assertEqual(result.regions[0].orientation, "vertical")


class RecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_blank_detection_survives_and_is_recovered(self):
        region = blank_region()
        self.assertTrue(region.recognition_missing)
        self.assertEqual(region.source_text, "")
        self.assertTrue(TranslationPipeline._keep_refinement_candidate(region))
        refiner = MangaOcrRefiner()
        refiner._model = FakeManga("エミリア")
        result = await refiner.refine(Image.new("RGB", (1000, 2000)), [region])
        self.assertEqual(result.regions[0].source_text, "エミリア")
        self.assertFalse(result.regions[0].recognition_missing)
        self.assertTrue(TranslationPipeline._keep_text_block(result.regions[0]))
        self.assertEqual(result.regions[0].source_segment_bboxes, region.source_segment_bboxes)

    async def test_unread_boxes_have_a_bounded_budget_and_remain_untranslated_on_failure(self):
        refiner = MangaOcrRefiner(max_blocks_per_page=2)
        refiner._model = FakeManga("not Japanese")
        result = await refiner.refine(Image.new("RGB", (1000, 2000)), [blank_region()] * 5)
        self.assertEqual(result.timings.selected_blocks, 2)
        self.assertEqual(len(refiner._model.crops), 2)
        self.assertEqual(TranslationPipeline._readable_after_recovery(result.regions, (1000, 2000)), [])

    async def test_weak_and_tiny_blank_detections_do_not_consume_recovery(self):
        weak = blank_region(.4)
        tiny = replace(blank_region(), bbox=BoundingBox(x=.1, y=.1, width=.005, height=.005))
        huge = replace(blank_region(), bbox=BoundingBox(x=0, y=0, width=1, height=1))
        refiner = MangaOcrRefiner()
        for region in [weak, tiny, huge]:
            self.assertFalse(TranslationPipeline._keep_refinement_candidate(region))
            self.assertFalse(refiner.should_refine(region))

    def test_readable_duplicate_wins_over_high_detector_confidence(self):
        blank = blank_region()
        readable = replace(blank, source_text="エミリア", recognition_missing=False, confidence=.8)
        self.assertEqual(TranslationPipeline._deduplicate_overlapping_regions([blank, readable]), [readable])

    async def test_partial_blank_group_can_recover_without_losing_known_columns(self):
        blank = blank_region()
        known = replace(blank, bbox=BoundingBox(x=.17, y=.1, width=.05, height=.3),
                        source_text="エミリア", recognition_missing=False, source_segment_bboxes=(), confidence=.9)
        merged = TranslationPipeline._merge_vertical_block([blank, known])
        self.assertTrue(merged.recognition_missing)
        refiner = MangaOcrRefiner()
        refiner._model = FakeManga("エミリアはここにいます")
        result = await refiner.refine(Image.new("RGB", (1000, 2000)), [merged])
        self.assertEqual(result.timings.refined_blocks, 1)
        self.assertEqual(len(result.regions[0].source_segment_bboxes), 2)
        # An unrelated/failed reading must keep only the previously readable
        # column's box. The missing column must not be cleaned or translated.
        refiner._model = FakeManga("まったく別の文章")
        failed = await refiner.refine(Image.new("RGB", (1000, 2000)), [merged])
        safe = TranslationPipeline._readable_after_recovery(failed.regions, (1000, 2000))
        self.assertEqual([r.source_text for r in safe], ["エミリア"])
        self.assertEqual(safe[0].source_segment_bboxes, (known.bbox,))

    def test_single_japanese_characters_survive_but_noise_does_not(self):
        char = replace(blank_region(), source_text="私", recognition_missing=False)
        self.assertTrue(TranslationPipeline._keep_refinement_candidate(char))
        self.assertTrue(TranslationPipeline._keep_text_block(char))
        for text in ["O", "4", "・", "?"]:
            noisy = replace(char, source_text=text)
            self.assertFalse(TranslationPipeline._keep_refinement_candidate(noisy))
            self.assertFalse(TranslationPipeline._keep_text_block(noisy))

    def test_small_character_fragment_needs_a_same_style_neighbour(self):
        image = Image.new("RGB", (1000, 2000), "white")
        char = RecognizedRegion(BoundingBox(x=.1, y=.1, width=.02, height=.02), "私", .6, "vertical")
        line = RecognizedRegion(BoundingBox(x=.1, y=.125, width=.02, height=.2), "どうすれば", .95, "vertical")
        draw = ImageDraw.Draw(image)
        for r in (char, line):
            b = r.bbox
            draw.rectangle((b.x * 1000, b.y * 2000, (b.x+b.width) * 1000, (b.y+b.height) * 2000), fill="black")
        self.assertFalse(TranslationPipeline._keep_refinement_candidate(char))
        self.assertTrue(TranslationPipeline._keep_refinement_candidate(char, [char, line], image))
        blocks = TranslationPipeline._group_vertical_text_blocks([char, line], image)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].source_text, "私\nどうすれば")

    def test_count_mismatch_never_shifts_readings_and_blank_cache_roundtrips(self):
        region = blank_region()
        detected = [DetectedRegion(region.bbox, .95)]
        with self.assertRaisesRegex(ValueError, "different number"):
            PaddleOcrExtractor.parse_recognition_payloads([], detected, (1000, 2000))
        adapter = TypeAdapter(OcrExtraction)
        extraction = OcrExtraction([region], OcrTimings())
        with TemporaryDirectory() as tmp:
            cache = StageCache(tmp)
            cache.put("ocr", "a" * 64, adapter.dump_python(extraction, mode="json"))
            self.assertEqual(adapter.validate_python(cache.get("ocr", "a" * 64)), extraction)

    async def test_pipeline_translates_recovered_text_and_keeps_original_dimensions(self):
        class Extractor:
            async def extract(self, image):
                return OcrExtraction([blank_region()], OcrTimings())

        refiner = MangaOcrRefiner()
        refiner._model = FakeManga("エミリア")
        buffer = BytesIO()
        Image.new("RGB", (1000, 2000), "white").save(buffer, format="PNG")
        async def progress(*args):
            pass
        pipeline = TranslationPipeline(extractor=Extractor(), block_refiner=refiner)
        result = await pipeline.process(buffer.getvalue(), None, progress)
        self.assertEqual((result.image_width, result.image_height), (1000, 2000))
        self.assertEqual(result.regions[0].source_text, "エミリア")
        refiner._model = FakeManga("unreadable")
        failed = await pipeline.process(buffer.getvalue(), None, progress)
        self.assertEqual(failed.regions, [])


if __name__ == "__main__":
    unittest.main()
