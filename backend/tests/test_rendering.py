import unittest
from io import BytesIO

from PIL import Image, ImageDraw
import numpy as np

from pixiv_translate.models import BoundingBox, TextRegion
from pixiv_translate.rendering import RasterRenderer


def region_for(
    source: BoundingBox,
    overlay: BoundingBox,
    translation: str,
) -> TextRegion:
    return TextRegion(
        id="region-1",
        source_bbox=source,
        overlay_bbox=overlay,
        source_text="source",
        source_segments=["source"],
        translated_text=translation,
        confidence=0.9,
        orientation="vertical",
    )


class RasterRendererTest(unittest.TestCase):
    def test_detects_white_panel_masks_text_and_typesets_translation(self) -> None:
        image = Image.new("RGB", (480, 640), (105, 135, 105))
        draw = ImageDraw.Draw(image)
        draw.rectangle((70, 55, 305, 585), fill="white", outline="black", width=6)
        for column in (140, 180, 220):
            for top in range(125, 500, 48):
                draw.rectangle((column, top, column + 13, top + 31), fill="black")
                draw.rectangle((column - 5, top + 12, column + 18, top + 18), fill="black")

        region = region_for(
            BoundingBox(x=0.27, y=0.18, width=0.24, height=0.63),
            BoundingBox(x=0.13, y=0.08, width=0.55, height=0.84),
            "A rare half-elf spirit arts user who may one day stand at the summit of the kingdom.",
        )
        result = RasterRenderer().render(image, [region])

        self.assertTrue(result.image_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(len(result.regions), 1)
        rendered_region = result.regions[0]
        self.assertEqual(rendered_region.cleanup_mode, "masked")
        self.assertGreater(rendered_region.text_mask_pixels, 100)
        self.assertGreaterEqual(rendered_region.typeset_font_size, 7)
        self.assertLess(rendered_region.bubble_bbox.x, region.source_bbox.x)
        self.assertGreater(rendered_region.bubble_bbox.width, region.source_bbox.width)
        rendered = Image.open(BytesIO(result.image_bytes))
        self.assertEqual(rendered.size, image.size)
        self.assertGreater(result.timings.total_ms, 0)

    def test_no_container_uses_compact_outline_without_opaque_cover(self) -> None:
        class FailingWorker:
            def inpaint(self, *_args):
                raise RuntimeError("worker unavailable")

        image = Image.new("RGB", (320, 240), (40, 70, 110))
        draw = ImageDraw.Draw(image)
        draw.rectangle((125, 50, 145, 190), fill=(10, 15, 20))
        region = region_for(
            BoundingBox(x=0.38, y=0.2, width=0.09, height=0.62),
            BoundingBox(x=0.2, y=0.16, width=0.48, height=0.7),
            "Fallback translation",
        )

        result = RasterRenderer(inpaint_worker=FailingWorker()).render(image, [region])

        rendered_region = result.regions[0]
        self.assertEqual(rendered_region.cleanup_mode, "outlined_overlay")
        self.assertLessEqual(rendered_region.bubble_bbox.height, 0.58)
        self.assertLessEqual(
            rendered_region.bubble_bbox.width * rendered_region.bubble_bbox.height,
            0.18,
        )
        rendered = Image.open(BytesIO(result.image_bytes)).convert("RGB")
        self.assertEqual(rendered.getpixel((70, 45)), image.getpixel((70, 45)))

    def test_textured_green_artwork_is_not_detected_as_a_bubble(self) -> None:
        image = Image.new("RGB", (360, 480), (55, 120, 50))
        draw = ImageDraw.Draw(image)
        for offset in range(0, 480, 12):
            draw.line((0, offset, 360, offset + 80), fill=(125, 190, 80), width=5)
        region = region_for(
            BoundingBox(x=0.05, y=0.1, width=0.16, height=0.55),
            BoundingBox(x=0.02, y=0.08, width=0.35, height=0.6),
            "Outlined English",
        )

        result = RasterRenderer(inpaint_worker=object()).render(image, [region])

        self.assertIn(
            result.regions[0].cleanup_mode,
            {"outlined_overlay", "inpainted_outline"},
        )

    def test_pale_artwork_behind_outlined_glyphs_is_not_a_bubble(self) -> None:
        image = Image.new("RGB", (360, 480), (58, 120, 54))
        draw = ImageDraw.Draw(image)
        draw.ellipse((190, -30, 410, 510), fill=(235, 222, 218))
        for offset in range(-20, 500, 18):
            draw.line((205, offset, 355, offset + 95), fill=(150, 135, 155), width=5)
        for top in range(35, 420, 34):
            draw.rectangle((280, top, 324, top + 23), fill=(112, 45, 145))
            draw.rectangle((287, top + 4, 317, top + 18), fill="white")
        region = region_for(
            BoundingBox(x=0.76, y=0.06, width=0.16, height=0.84),
            BoundingBox(x=0.68, y=0.05, width=0.3, height=0.58),
            "Outlined dialogue",
        )

        result = RasterRenderer(inpaint_worker=object()).render(image, [region])

        self.assertEqual(result.regions[0].cleanup_mode, "outlined_overlay")

    def test_inpainting_is_bounded_to_the_generated_mask(self) -> None:
        class RedWorker:
            def inpaint(self, pixels, _mask, _radius):
                changed = pixels.copy()
                changed[:] = (255, 0, 0)
                return changed

        image = Image.new("RGB", (300, 400), (50, 110, 55))
        draw = ImageDraw.Draw(image)
        for top in range(80, 300, 48):
            draw.rectangle((30, top, 58, top + 16), fill=(65, 25, 95))
            draw.rectangle((36, top + 3, 52, top + 13), fill="white")
        region = region_for(
            BoundingBox(x=0.08, y=0.18, width=0.14, height=0.6),
            BoundingBox(x=0.02, y=0.15, width=0.28, height=0.6),
            "",
        )

        result = RasterRenderer(inpaint_worker=RedWorker()).render(image, [region])
        rendered = np.asarray(Image.open(BytesIO(result.image_bytes)).convert("RGB"))
        source = np.asarray(image)

        self.assertEqual(result.regions[0].cleanup_mode, "inpainted_outline")
        self.assertTrue(np.array_equal(rendered[:, 200:], source[:, 200:]))

    def test_word_wrapper_never_splits_tokens(self) -> None:
        renderer = RasterRenderer()
        image = Image.new("RGB", (300, 200), "white")
        draw = ImageDraw.Draw(image)
        font = renderer._font(18)

        lines = renderer._wrap_words(
            draw,
            "preserve every complete word",
            font,
            130,
        )

        self.assertIsNotNone(lines)
        self.assertEqual(" ".join(lines), "preserve every complete word")


if __name__ == "__main__":
    unittest.main()
