import unittest
from io import BytesIO

from PIL import Image, ImageDraw

from pixiv_translate.models import BoundingBox, TextRegion
from pixiv_translate.rendering import RasterRenderer, cv2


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
        if cv2 is None:
            self.skipTest("OpenCV cleanup extra is not installed")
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
        self.assertEqual(rendered_region.cleanup_mode, "inpaint")
        self.assertGreater(rendered_region.text_mask_pixels, 100)
        self.assertGreaterEqual(rendered_region.typeset_font_size, 7)
        self.assertLess(rendered_region.bubble_bbox.x, region.source_bbox.x)
        self.assertGreater(rendered_region.bubble_bbox.width, region.source_bbox.width)
        rendered = Image.open(BytesIO(result.image_bytes))
        self.assertEqual(rendered.size, image.size)
        self.assertGreater(result.timings.total_ms, 0)

    def test_uses_opaque_readable_cover_when_no_container_is_found(self) -> None:
        image = Image.new("RGB", (320, 240), (40, 70, 110))
        draw = ImageDraw.Draw(image)
        draw.rectangle((125, 50, 145, 190), fill=(10, 15, 20))
        region = region_for(
            BoundingBox(x=0.38, y=0.2, width=0.09, height=0.62),
            BoundingBox(x=0.2, y=0.16, width=0.48, height=0.7),
            "Fallback translation",
        )

        result = RasterRenderer().render(image, [region])

        self.assertEqual(result.regions[0].cleanup_mode, "covered")
        self.assertAlmostEqual(
            result.regions[0].bubble_bbox.x,
            region.overlay_bbox.x,
            places=2,
        )
        self.assertAlmostEqual(
            result.regions[0].bubble_bbox.width,
            region.overlay_bbox.width,
            places=2,
        )
        rendered = Image.open(BytesIO(result.image_bytes)).convert("RGB")
        self.assertGreater(sum(rendered.getpixel((70, 45))), 600)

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
