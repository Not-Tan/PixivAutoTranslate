import unittest
from dataclasses import replace
from io import BytesIO

from PIL import Image, ImageDraw
import numpy as np

from pixiv_translate.models import BoundingBox, JobStage
from pixiv_translate.ocr import (
    DetectedRegion,
    OcrExtraction,
    OcrTimings,
    PaddleOcrExtractor,
    RecognizedRegion,
)
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.refiners import BlockRefinement, RefinementTimings
from pixiv_translate.rendering import RasterRenderer
from pixiv_translate.translators import TranslationOutput, TranslationTimings


def outlined_image_bytes(
    boxes: list[BoundingBox],
    size: tuple[int, int] = (200, 300),
) -> bytes:
    image = Image.new("RGB", size, (70, 125, 65))
    draw = ImageDraw.Draw(image)
    for box in boxes:
        left = round(box.x * size[0])
        right = round((box.x + box.width) * size[0])
        top = round(box.y * size[1])
        bottom = round((box.y + box.height) * size[1])
        for glyph_top in range(top + 2, bottom - 5, 10):
            draw.rectangle((left, glyph_top, right, glyph_top + 7), fill=(20, 20, 24))
            draw.rectangle((left + 2, glyph_top + 2, right - 2, glyph_top + 5), fill="white")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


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
        self.assertLessEqual(
            result.regions[0].overlay_bbox.x + result.regions[0].overlay_bbox.width,
            1,
        )
        serialized_region = result.model_dump()["regions"][0]
        self.assertIn("source_bbox", serialized_region)
        self.assertEqual(len(serialized_region["source_segment_bboxes"]), 1)
        self.assertIn("overlay_bbox", serialized_region)
        self.assertNotIn("bbox", serialized_region)
        self.assertEqual(
            [stage for stage, _ in events],
            [
                JobStage.DETECTING,
                JobStage.RECOGNIZING,
                JobStage.TRANSLATING,
                JobStage.INPAINTING,
            ],
        )

    async def test_pipeline_attaches_a_rendered_png_when_enabled(self) -> None:
        image_file = BytesIO()
        Image.new("RGB", (320, 480), "white").save(image_file, format="PNG")
        inpainting_payloads = []

        async def progress(stage, _message, _value, payload):
            if stage == JobStage.INPAINTING:
                inpainting_payloads.append(payload)

        result = await TranslationPipeline(renderer=RasterRenderer()).process(
            image_file.getvalue(),
            None,
            progress,
        )

        self.assertTrue(result.rendered_image_available)
        self.assertTrue(result._rendered_image_bytes.startswith(b"\x89PNG"))
        self.assertGreater(result.diagnostics.rendered_image_bytes, 0)
        self.assertIsNotNone(result.regions[0].bubble_bbox)
        self.assertIn(
            result.regions[0].cleanup_mode,
            {
                "solid_cover",
                "gradient_cover",
                "inpainted_cover",
                "fallback_cover",
            },
        )
        self.assertEqual(inpainting_payloads, [{"mode": "raster"}])

    def test_tiny_or_weak_ocr_noise_is_filtered(self) -> None:
        noise = RecognizedRegion(
            bbox=BoundingBox(x=0.5, y=0.5, width=0.03, height=0.03),
            source_text="O",
            confidence=0.43,
            orientation="unknown",
        )
        japanese = replace(noise, source_text="\u30a8", confidence=0.43)
        confident_latin = replace(noise, source_text="AB", confidence=0.95)

        self.assertFalse(TranslationPipeline._keep_text_block(noise))
        self.assertFalse(TranslationPipeline._keep_text_block(japanese))
        self.assertTrue(TranslationPipeline._keep_text_block(confident_latin))
        self.assertFalse(TranslationPipeline._keep_refinement_candidate(japanese))

    def test_overlapping_duplicate_readings_keep_the_strongest_box(self) -> None:
        first = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.1, height=0.5),
            source_text="エミリア",
            confidence=0.94,
            orientation="vertical",
        )
        duplicate = replace(
            first,
            bbox=BoundingBox(x=0.105, y=0.11, width=0.095, height=0.48),
            source_text="エミリ了",
            confidence=0.62,
        )
        adjacent = replace(
            first,
            bbox=BoundingBox(x=0.22, y=0.1, width=0.1, height=0.5),
            source_text="別の列",
            confidence=0.9,
        )

        retained = TranslationPipeline._deduplicate_overlapping_regions(
            [duplicate, adjacent, first]
        )

        self.assertEqual(len(retained), 2)
        self.assertIn(first, retained)
        self.assertIn(adjacent, retained)

    def test_merged_block_retains_each_source_segment_box(self) -> None:
        right_box = BoundingBox(x=0.22, y=0.1, width=0.08, height=0.5)
        left_box = BoundingBox(x=0.12, y=0.1, width=0.08, height=0.5)
        regions = [
            RecognizedRegion(
                bbox=right_box,
                source_text="右列",
                source_segment_bboxes=(right_box,),
                confidence=0.9,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=left_box,
                source_text="左列",
                source_segment_bboxes=(left_box,),
                confidence=0.9,
                orientation="vertical",
            ),
        ]

        merged = TranslationPipeline._merge_vertical_block(regions)

        self.assertEqual(merged.source_segments, ("右列", "左列"))
        self.assertEqual(merged.source_segment_bboxes, (right_box, left_box))

    def test_uncorroborated_low_confidence_manga_ocr_is_filtered(self) -> None:
        hallucination = RecognizedRegion(
            bbox=BoundingBox(x=0.1, y=0.1, width=0.25, height=0.5),
            source_text="\u5fc3\u7406\u5b66",
            source_segments=("Mmp",),
            confidence=0.41,
            orientation="vertical",
            recognition_provider="mangaocr",
        )

        self.assertFalse(TranslationPipeline._keep_text_block(hallucination))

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

    def test_vertical_columns_merge_without_absorbing_a_separate_panel(self) -> None:
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.13, y=0.12, width=0.04, height=0.68),
                source_text="left column",
                confidence=0.8,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.18, y=0.08, width=0.04, height=0.72),
                source_text="right column",
                confidence=1.0,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.72, y=0.05, width=0.06, height=0.28),
                source_text="separate title",
                confidence=0.95,
                orientation="vertical",
            ),
        ]

        blocks = TranslationPipeline._group_vertical_text_blocks(regions)

        self.assertEqual(len(blocks), 2)
        merged = next(block for block in blocks if len(block.source_segments) == 2)
        self.assertEqual(merged.source_segments, ("right column", "left column"))
        self.assertEqual(merged.source_text, "right column\nleft column")
        self.assertAlmostEqual(merged.bbox.x, 0.13)
        self.assertAlmostEqual(merged.bbox.y, 0.08)
        self.assertAlmostEqual(merged.bbox.width, 0.09)
        self.assertAlmostEqual(merged.bbox.height, 0.72)

    def test_split_vertical_column_fragments_stay_top_to_bottom(self) -> None:
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.20, y=0.10, width=0.04, height=0.15),
                source_text="right top",
                confidence=0.9,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.202, y=0.265, width=0.04, height=0.15),
                source_text="right bottom",
                confidence=0.9,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.15, y=0.10, width=0.04, height=0.32),
                source_text="left column",
                confidence=0.9,
                orientation="vertical",
            ),
        ]

        blocks = TranslationPipeline._group_vertical_text_blocks(regions)

        self.assertEqual(len(blocks), 1)
        self.assertEqual(
            blocks[0].source_segments,
            ("right top", "right bottom", "left column"),
        )

    def test_neighbor_chain_cannot_merge_across_an_image(self) -> None:
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=x, y=0.1, width=0.04, height=0.7),
                source_text=f"column {index}",
                confidence=0.9,
                orientation="vertical",
            )
            for index, x in enumerate((0.05, 0.12, 0.19, 0.26, 0.33, 0.40))
        ]

        blocks = TranslationPipeline._group_vertical_text_blocks(regions)

        self.assertGreater(len(blocks), 1)
        self.assertTrue(
            all(
                block.bbox.width
                <= TranslationPipeline.MAX_MERGED_VERTICAL_BLOCK_WIDTH
                for block in blocks
            )
        )

    def test_style_aware_grouping_separates_black_and_purple_dialogue(self) -> None:
        image = Image.new("RGB", (400, 600), (85, 145, 75))
        draw = ImageDraw.Draw(image)
        specifications = [
            (0.05, 0.04, (20, 20, 24), "upper left A"),
            (0.11, 0.04, (20, 20, 24), "upper left B"),
            (0.05, 0.375, (126, 65, 155), "lower left A"),
            (0.11, 0.375, (126, 65, 155), "lower left B"),
            (0.70, 0.05, (20, 20, 24), "upper right A"),
            (0.76, 0.05, (20, 20, 24), "upper right B"),
            (0.70, 0.42, (126, 65, 155), "lower right A"),
            (0.76, 0.42, (126, 65, 155), "lower right B"),
        ]
        regions = []
        for x, y, outline, text in specifications:
            height = 0.32 if "left" in text else 0.25
            box = BoundingBox(x=x, y=y, width=0.045, height=height)
            regions.append(
                RecognizedRegion(
                    bbox=box,
                    source_text=text,
                    confidence=0.95,
                    orientation="vertical",
                )
            )
            left, top = round(x * image.width), round(y * image.height)
            right = round((x + box.width) * image.width)
            bottom = round((y + box.height) * image.height)
            for glyph_top in range(top + 3, bottom - 7, 13):
                draw.rectangle(
                    (left + 2, glyph_top, right - 2, glyph_top + 9),
                    fill=outline,
                )
                draw.rectangle(
                    (left + 5, glyph_top + 2, right - 5, glyph_top + 7),
                    fill="white",
                )

        blocks = TranslationPipeline._group_vertical_text_blocks(regions, image)

        self.assertEqual(len(blocks), 4)
        self.assertEqual(sorted(len(block.source_segments) for block in blocks), [2, 2, 2, 2])

    def test_uncertain_stacked_regions_remain_separate(self) -> None:
        image = Image.new("RGB", (300, 500), (80, 140, 70))
        regions = [
            RecognizedRegion(
                bbox=BoundingBox(x=0.1, y=0.1, width=0.06, height=0.2),
                source_text="top",
                confidence=0.9,
                orientation="vertical",
            ),
            RecognizedRegion(
                bbox=BoundingBox(x=0.1, y=0.315, width=0.06, height=0.2),
                source_text="bottom",
                confidence=0.9,
                orientation="vertical",
            ),
        ]

        blocks = TranslationPipeline._group_vertical_text_blocks(regions, image)

        self.assertEqual(len(blocks), 2)

    async def test_pipeline_translates_a_vertical_block_once(self) -> None:
        class Extractor:
            async def extract(self, image):
                return OcrExtraction(
                    regions=[
                        RecognizedRegion(
                            bbox=BoundingBox(
                                x=0.13, y=0.12, width=0.04, height=0.68
                            ),
                            source_text="left column",
                            confidence=0.8,
                            orientation="vertical",
                        ),
                        RecognizedRegion(
                            bbox=BoundingBox(
                                x=0.18, y=0.08, width=0.04, height=0.72
                            ),
                            source_text="right column",
                            confidence=1.0,
                            orientation="vertical",
                        ),
                    ],
                    timings=OcrTimings(total_ms=1),
                )

        class CapturingTranslator:
            ordered_text = None

            async def translate(self, ordered_text):
                self.ordered_text = ordered_text
                return TranslationOutput(
                    texts=["one translated paragraph"],
                    timings=TranslationTimings(total_ms=1),
                )

        boxes = [
            BoundingBox(x=0.13, y=0.12, width=0.04, height=0.68),
            BoundingBox(x=0.18, y=0.08, width=0.04, height=0.72),
        ]
        translator = CapturingTranslator()
        recognition_payload = None

        async def progress(stage, _message, _value, payload):
            nonlocal recognition_payload
            if stage == JobStage.RECOGNIZING:
                recognition_payload = payload

        result = await TranslationPipeline(Extractor(), translator).process(
            outlined_image_bytes(boxes), None, progress
        )

        self.assertEqual(translator.ordered_text, ["right column\nleft column"])
        self.assertEqual(len(result.regions), 1)
        self.assertEqual(
            result.regions[0].source_segments,
            ["right column", "left column"],
        )
        self.assertEqual(result.regions[0].translated_text, "one translated paragraph")
        self.assertAlmostEqual(result.regions[0].source_bbox.x, 0.13)
        self.assertAlmostEqual(result.regions[0].source_bbox.width, 0.09)
        self.assertGreater(
            result.regions[0].overlay_bbox.width,
            result.regions[0].source_bbox.width,
        )
        self.assertGreaterEqual(result.regions[0].overlay_bbox.x, 0)
        self.assertLessEqual(
            result.regions[0].overlay_bbox.x
            + result.regions[0].overlay_bbox.width,
            1,
        )
        self.assertEqual(recognition_payload["region_count"], 2)
        self.assertEqual(recognition_payload["block_count"], 1)
        self.assertEqual(len(recognition_payload["recognized_text"]), 2)

    async def test_manga_ocr_refines_a_merged_block_before_translation(self) -> None:
        class Extractor:
            async def extract(self, _image):
                return OcrExtraction(
                    regions=[
                        RecognizedRegion(
                            bbox=BoundingBox(
                                x=0.13, y=0.12, width=0.04, height=0.68
                            ),
                            source_text="Paddle left",
                            confidence=0.82,
                            orientation="vertical",
                        ),
                        RecognizedRegion(
                            bbox=BoundingBox(
                                x=0.18, y=0.08, width=0.04, height=0.72
                            ),
                            source_text="Paddle right",
                            confidence=0.88,
                            orientation="vertical",
                        ),
                    ],
                    timings=OcrTimings(total_ms=1),
                )

        class Refiner:
            received = None

            async def refine(self, _image, regions):
                self.received = regions
                return BlockRefinement(
                    regions=[
                        replace(
                            regions[0],
                            source_text="マンガOCRの全文",
                            recognition_provider="mangaocr",
                        )
                    ],
                    timings=RefinementTimings(
                        inference_ms=20,
                        total_ms=21,
                        selected_blocks=1,
                        refined_blocks=1,
                    ),
                )

        class Translator:
            received = None

            async def translate(self, ordered_text):
                self.received = ordered_text
                return TranslationOutput(
                    texts=["refined translation"],
                    timings=TranslationTimings(total_ms=1),
                )

        boxes = [
            BoundingBox(x=0.13, y=0.12, width=0.04, height=0.68),
            BoundingBox(x=0.18, y=0.08, width=0.04, height=0.72),
        ]
        refiner = Refiner()
        translator = Translator()

        async def progress(*_args):
            return None

        result = await TranslationPipeline(
            Extractor(), translator, refiner
        ).process(outlined_image_bytes(boxes), None, progress)

        self.assertEqual(len(refiner.received), 1)
        self.assertEqual(
            refiner.received[0].source_segments,
            ("Paddle right", "Paddle left"),
        )
        self.assertEqual(translator.received, ["マンガOCRの全文"])
        self.assertEqual(result.regions[0].recognition_provider, "mangaocr")
        self.assertEqual(result.diagnostics.manga_ocr_selected_blocks, 1)
        self.assertEqual(result.diagnostics.manga_ocr_refined_blocks, 1)

    def test_vertical_overlay_expands_around_source_center(self) -> None:
        region = RecognizedRegion(
            bbox=BoundingBox(x=0.4, y=0.1, width=0.08, height=0.6),
            source_text="vertical",
            confidence=0.9,
            orientation="vertical",
        )

        overlay = TranslationPipeline._overlay_bbox(region)

        self.assertAlmostEqual(overlay.width, 0.33)
        self.assertAlmostEqual(overlay.x, 0.275)
        self.assertEqual(overlay.y, region.bbox.y)
        self.assertEqual(overlay.height, region.bbox.height)

    def test_vertical_overlay_clamps_to_both_image_edges(self) -> None:
        left_region = RecognizedRegion(
            bbox=BoundingBox(x=0.01, y=0.1, width=0.04, height=0.8),
            source_text="left edge",
            confidence=0.9,
            orientation="vertical",
        )
        right_region = RecognizedRegion(
            bbox=BoundingBox(x=0.94, y=0.1, width=0.04, height=0.8),
            source_text="right edge",
            confidence=0.9,
            orientation="vertical",
        )

        left_overlay = TranslationPipeline._overlay_bbox(left_region)
        right_overlay = TranslationPipeline._overlay_bbox(right_region)

        self.assertEqual(left_overlay.x, 0)
        self.assertAlmostEqual(right_overlay.x + right_overlay.width, 1)

    def test_horizontal_overlay_keeps_exact_source_box(self) -> None:
        region = RecognizedRegion(
            bbox=BoundingBox(x=0.2, y=0.3, width=0.4, height=0.1),
            source_text="horizontal",
            confidence=0.9,
            orientation="horizontal",
        )

        overlay = TranslationPipeline._overlay_bbox(region)

        self.assertEqual(overlay, region.bbox)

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

    def test_paddle_detection_is_resized_and_only_crops_are_recognized(self) -> None:
        class Detector:
            input_shape = None

            def predict(self, input, **_kwargs):
                self.input_shape = input.shape
                return [
                    {
                        "res": {
                            "dt_polys": [
                                [[100, 100], [160, 100], [160, 700], [100, 700]]
                            ],
                            "dt_scores": [0.91],
                        }
                    }
                ]

        class Recognizer:
            crop_shapes = None

            def predict(self, input, **_kwargs):
                self.crop_shapes = [crop.shape for crop in input]
                return [{"res": {"rec_text": "縦書き", "rec_score": 0.87}}]

        detector = Detector()
        recognizer = Recognizer()
        extractor = PaddleOcrExtractor(detection_max_side=1920)
        extractor.SPARSE_DETECTION_LIMIT = 0
        extractor._detector = detector
        extractor._recognizer = recognizer

        extraction = extractor._extract_sync(Image.new("RGB", (3000, 1500), "white"))

        self.assertEqual(max(detector.input_shape[:2]), 1920)
        self.assertEqual(len(recognizer.crop_shapes), 1)
        self.assertLess(
            recognizer.crop_shapes[0][0] * recognizer.crop_shapes[0][1],
            3000 * 1500,
        )
        self.assertGreater(
            recognizer.crop_shapes[0][1], recognizer.crop_shapes[0][0]
        )
        self.assertEqual(extraction.regions[0].source_text, "縦書き")
        self.assertEqual(extraction.timings.detection_input_width, 1920)
        self.assertEqual(extraction.timings.detection_input_height, 960)
        self.assertEqual(extraction.timings.detection_passes, 1)
        self.assertEqual(extraction.timings.recognition_crops, 1)

    def test_sparse_image_gets_upscaled_overlapping_tile_passes(self) -> None:
        class Detector:
            input_shapes = []

            def predict(self, input, **_kwargs):
                self.input_shapes.append(input.shape)
                height, width = input.shape[:2]

                def polygon(left, top, right, bottom):
                    return [
                        [left * width, top * height],
                        [right * width, top * height],
                        [right * width, bottom * height],
                        [left * width, bottom * height],
                    ]

                call = len(self.input_shapes)
                if call == 1:
                    polygons = [polygon(0.70, 0.10, 0.85, 0.45)]
                    scores = [0.80]
                elif call == 2:
                    polygons = []
                    scores = []
                else:
                    # Coordinates are local to the 0.45-1.0 right tile. The
                    # first maps onto the primary box; the second is new.
                    polygons = [
                        polygon(0.4545, 0.10, 0.7273, 0.45),
                        polygon(0.5455, 0.55, 0.8182, 0.90),
                    ]
                    scores = [0.80, 0.92]
                return [{"res": {"dt_polys": polygons, "dt_scores": scores}}]

        class Recognizer:
            crop_shapes = []

            def predict(self, input, **_kwargs):
                self.crop_shapes = [crop.shape for crop in input]
                return [
                    {
                        "res": {
                            "rec_text": f"\u6587\u5b57{index}",
                            "rec_score": 0.9,
                        }
                    }
                    for index, _crop in enumerate(input)
                ]

        detector = Detector()
        recognizer = Recognizer()
        extractor = PaddleOcrExtractor(detection_max_side=1920)
        extractor._detector = detector
        extractor._recognizer = recognizer

        extraction = extractor._extract_sync(
            Image.new("RGB", (800, 1200), "white")
        )

        self.assertEqual(
            [max(shape[:2]) for shape in detector.input_shapes],
            [1200, 1600, 1600],
        )
        self.assertEqual(len(extraction.regions), 2)
        self.assertEqual(len(recognizer.crop_shapes), 2)
        self.assertEqual(extraction.timings.detection_passes, 3)
        self.assertEqual(extraction.timings.recognition_crops, 2)

    def test_detection_payload_maps_to_original_normalized_crop(self) -> None:
        detected = PaddleOcrExtractor.parse_detection_payloads(
            [
                {
                    "res": {
                        "dt_polys": [
                            [[20, 10], [40, 10], [40, 150], [20, 150]]
                        ],
                        "dt_scores": [0.8],
                    }
                }
            ],
            (200, 200),
        )
        crop = PaddleOcrExtractor._crop_region(
            Image.new("RGB", (400, 400), "white"), detected[0].bbox
        )
        recognized = PaddleOcrExtractor.parse_recognition_payloads(
            [{"res": {"rec_text": "日本語", "rec_score": 0.9}}],
            detected,
            (400, 400),
        )

        self.assertEqual(len(detected), 1)
        self.assertGreater(crop.width, crop.height)
        self.assertEqual(recognized[0].bbox, detected[0].bbox)
        self.assertEqual(recognized[0].confidence, 0.8)
        self.assertEqual(recognized[0].orientation, "vertical")

    def test_high_evidence_outline_proposal_survives_blank_paddle_recognition(self) -> None:
        detection = DetectedRegion(
            bbox=BoundingBox(x=0.02, y=0.4, width=0.2, height=0.5),
            confidence=0.82,
            fallback_text="?",
        )

        recognized = PaddleOcrExtractor.parse_recognition_payloads(
            [{"res": {"rec_text": "", "rec_score": 0.0}}],
            [detection],
            (300, 500),
        )

        self.assertEqual(recognized[0].source_text, "?")
        self.assertEqual(recognized[0].confidence, 0.82)

    def test_purple_outlined_edge_text_gets_a_conservative_detection_proposal(self) -> None:
        image = Image.new("RGB", (300, 500), (70, 135, 65))
        draw = ImageDraw.Draw(image)
        for top in range(170, 455, 22):
            draw.rectangle((15, top, 64, top + 15), fill=(125, 55, 155))
            draw.rectangle((22, top + 3, 57, top + 12), fill="white")

        proposals = PaddleOcrExtractor._outlined_color_detections(image, np)

        self.assertEqual(len(proposals), 1)
        self.assertLess(proposals[0].bbox.x, 0.1)
        self.assertGreater(proposals[0].bbox.height, 0.45)

    def test_green_texture_does_not_create_an_outlined_text_proposal(self) -> None:
        image = Image.new("RGB", (300, 500), (70, 135, 65))
        draw = ImageDraw.Draw(image)
        for top in range(0, 500, 20):
            draw.ellipse((0, top, 80, top + 30), fill=(175, 230, 145))

        proposals = PaddleOcrExtractor._outlined_color_detections(image, np)

        self.assertEqual(proposals, [])

    def test_detection_touching_the_right_edge_survives_float_rounding(self) -> None:
        # These inputs made x + width land one ulp above 1.0 and failed the page.
        box = PaddleOcrExtractor._normalize_box([100, 40, 1136, 400], 1136, 1600)

        self.assertLessEqual(box.x + box.width, 1)
        self.assertAlmostEqual(box.x + box.width, 1, places=12)

    def test_right_tile_detection_maps_back_inside_the_image(self) -> None:
        inner = PaddleOcrExtractor._normalize_box([325, 40, 600, 400], 600, 1600)

        mapped = PaddleOcrExtractor._map_detection_from_tile(
            DetectedRegion(bbox=inner, confidence=0.9),
            BoundingBox(x=0.45, y=0.0, width=0.55, height=1.0),
        )

        self.assertLessEqual(mapped.bbox.x + mapped.bbox.width, 1)
        self.assertAlmostEqual(mapped.bbox.x + mapped.bbox.width, 1, places=12)

    def test_box_that_genuinely_leaves_the_image_is_still_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "normalized image bounds"):
            BoundingBox(x=0.6, y=0.1, width=0.5, height=0.2)
        with self.assertRaisesRegex(ValueError, "normalized image bounds"):
            BoundingBox(x=0.1, y=0.9, width=0.2, height=0.100001)


if __name__ == "__main__":
    unittest.main()
