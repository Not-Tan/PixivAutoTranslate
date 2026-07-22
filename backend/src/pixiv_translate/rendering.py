from __future__ import annotations

import os
from collections import deque
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import perf_counter
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .models import BoundingBox, TextRegion

try:
    import numpy as np
except ImportError:  # pragma: no cover - exercised by the Pillow fallback
    np = None

# Kept as a compatibility export for older callers. Raster cleanup deliberately
# avoids OpenCV because its native worker pool can terminate the backend when it
# is mixed with PaddleOCR's runtime on Windows.
cv2 = None


@dataclass(frozen=True)
class RasterTimings:
    bubble_detection_ms: float = 0.0
    text_mask_ms: float = 0.0
    cleanup_ms: float = 0.0
    typesetting_ms: float = 0.0
    encoding_ms: float = 0.0
    total_ms: float = 0.0


@dataclass(frozen=True)
class RasterizationResult:
    image_bytes: bytes
    regions: list[TextRegion]
    timings: RasterTimings


@dataclass(frozen=True)
class _PixelBox:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def area(self) -> int:
        return self.width * self.height

    def union(self, other: _PixelBox) -> _PixelBox:
        return _PixelBox(
            min(self.left, other.left),
            min(self.top, other.top),
            max(self.right, other.right),
            max(self.bottom, other.bottom),
        )


@dataclass(frozen=True)
class _Bubble:
    box: _PixelBox
    detected: bool
    background: tuple[int, int, int]
    luminance: float


@dataclass
class _RegionPlan:
    region: TextRegion
    source_box: _PixelBox
    typeset_box: _PixelBox
    bubble: _Bubble
    mask: Any
    mask_pixels: int


class RasterRenderer:
    """Clean source glyphs and draw fitted translations into local text areas."""

    def __init__(
        self,
        font_path: str | None = None,
        inpaint_radius: int = 3,
        min_font_size: int = 7,
        max_font_size: int = 72,
    ) -> None:
        if not 1 <= inpaint_radius <= 15:
            raise ValueError("inpaint_radius must be between 1 and 15.")
        self.font_path = self._resolve_font(font_path)
        self.inpaint_radius = inpaint_radius
        self.min_font_size = min_font_size
        self.max_font_size = max_font_size
        self._font_cache: dict[int, ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

    def render(
        self,
        image: Image.Image,
        regions: list[TextRegion],
    ) -> RasterizationResult:
        total_started = perf_counter()
        original = image.convert("RGB")
        width, height = original.size
        pixel_image = np.asarray(original).copy() if np is not None else None
        gray_image = self._gray(pixel_image)
        plans: list[_RegionPlan] = []

        bubble_detection_ms = 0.0
        text_mask_ms = 0.0
        for region in regions:
            source_box = self._pixel_box(region.source_bbox, width, height)
            overlay_box = self._pixel_box(region.overlay_bbox, width, height)

            started = perf_counter()
            bubble = self._detect_bubble(
                pixel_image,
                gray_image,
                source_box,
                overlay_box,
                width,
                height,
            )
            bubble_detection_ms += (perf_counter() - started) * 1000

            started = perf_counter()
            mask = self._create_text_mask(
                pixel_image,
                gray_image,
                source_box,
                bubble,
                width,
                height,
            )
            mask_pixels = int(np.count_nonzero(mask)) if mask is not None else 0
            text_mask_ms += (perf_counter() - started) * 1000
            plans.append(
                _RegionPlan(
                    region=region,
                    source_box=source_box,
                    typeset_box=bubble.box if bubble.detected else overlay_box,
                    bubble=bubble,
                    mask=mask,
                    mask_pixels=mask_pixels,
                )
            )

        cleanup_started = perf_counter()
        canvas = self._clean_image(original, pixel_image, plans)
        cleanup_ms = (perf_counter() - cleanup_started) * 1000

        typesetting_started = perf_counter()
        updated_regions: list[TextRegion] = []
        for plan in plans:
            if not plan.bubble.detected:
                self._draw_fallback_cover(canvas, plan.typeset_box)
            font_size = self._draw_translation(
                canvas,
                plan.typeset_box,
                plan.region.translated_text,
                plan.bubble.detected,
            )
            updated_regions.append(
                plan.region.model_copy(
                    update={
                        "bubble_bbox": self._normalized_box(
                            plan.typeset_box, width, height
                        ),
                        "cleanup_mode": (
                            "masked"
                            if plan.bubble.detected and plan.mask_pixels > 0
                            else "covered"
                        ),
                        "text_mask_pixels": plan.mask_pixels,
                        "typeset_font_size": font_size,
                    }
                )
            )
        typesetting_ms = (perf_counter() - typesetting_started) * 1000

        encoding_started = perf_counter()
        output = BytesIO()
        canvas.save(output, format="PNG", optimize=True)
        image_bytes = output.getvalue()
        encoding_ms = (perf_counter() - encoding_started) * 1000

        return RasterizationResult(
            image_bytes=image_bytes,
            regions=updated_regions,
            timings=RasterTimings(
                bubble_detection_ms=bubble_detection_ms,
                text_mask_ms=text_mask_ms,
                cleanup_ms=cleanup_ms,
                typesetting_ms=typesetting_ms,
                encoding_ms=encoding_ms,
                total_ms=(perf_counter() - total_started) * 1000,
            ),
        )

    def _detect_bubble(
        self,
        pixel_image: Any,
        gray_image: Any,
        source_box: _PixelBox,
        overlay_box: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> _Bubble:
        fallback_background = self._sample_background(pixel_image, source_box)
        fallback = _Bubble(
            box=overlay_box,
            detected=False,
            background=fallback_background,
            luminance=self._luminance(fallback_background),
        )
        if np is None or pixel_image is None or gray_image is None:
            return fallback

        search = source_box.union(overlay_box)
        # OCR boxes normally hug glyphs, so search far enough along the text
        # axis to include a narration panel's top and bottom border.
        pad_x = max(
            6,
            round(image_width * 0.015),
            round(source_box.width * 0.25),
        )
        pad_y = max(
            6,
            round(image_height * 0.015),
            round(source_box.height * 0.2),
        )
        search = _PixelBox(
            max(0, search.left - pad_x),
            max(0, search.top - pad_y),
            min(image_width, search.right + pad_x),
            min(image_height, search.bottom + pad_y),
        )
        panel = self._detect_rectangular_panel(
            pixel_image,
            gray_image,
            source_box,
            search,
            image_width,
            image_height,
        )
        if panel is not None:
            return panel
        return self._detect_light_container(
            pixel_image,
            gray_image,
            source_box,
            search,
            image_width,
            image_height,
        )

    def _detect_rectangular_panel(
        self,
        pixel_image: Any,
        gray_image: Any,
        source_box: _PixelBox,
        search: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> _Bubble | None:
        """Find the long dark borders commonly used by narration panels."""
        dark = gray_image < 105
        source_rows = dark[source_box.top : source_box.bottom]
        if source_rows.size == 0:
            return None
        column_ratios = source_rows.mean(axis=0)
        left_candidates = [
            x
            for x in range(search.left, max(search.left, source_box.left - 1))
            if column_ratios[x] >= 0.52
        ]
        right_candidates = [
            x
            for x in range(min(image_width, source_box.right + 1), search.right)
            if column_ratios[x] >= 0.52
        ]
        if not left_candidates or not right_candidates:
            return None
        left_border = max(left_candidates)
        right_border = min(right_candidates)
        if right_border - left_border < source_box.width * 1.05:
            return None

        horizontal_slice = dark[:, left_border : right_border + 1]
        if horizontal_slice.size == 0:
            return None
        row_ratios = horizontal_slice.mean(axis=1)
        top_candidates = [
            y
            for y in range(search.top, max(search.top, source_box.top - 1))
            if row_ratios[y] >= 0.42
        ]
        bottom_candidates = [
            y
            for y in range(min(image_height, source_box.bottom + 1), search.bottom)
            if row_ratios[y] >= 0.42
        ]
        top_border = max(top_candidates) if top_candidates else search.top
        bottom_border = min(bottom_candidates) if bottom_candidates else search.bottom
        interior = _PixelBox(
            max(0, left_border + 1),
            max(0, top_border + 1),
            min(image_width, right_border),
            min(image_height, bottom_border),
        )
        if interior.width <= 2 or interior.height <= 2:
            return None
        containment = self._intersection(interior, source_box)
        if containment is None or containment.area / source_box.area < 0.7:
            return None

        pixels = pixel_image[
            interior.top : interior.bottom,
            interior.left : interior.right,
        ]
        interior_gray = gray_image[
            interior.top : interior.bottom,
            interior.left : interior.right,
        ]
        light_pixels = pixels[interior_gray >= 175]
        light_ratio = light_pixels.shape[0] / max(1, interior.area)
        if light_ratio < 0.42 or light_pixels.size == 0:
            return None
        background = tuple(int(value) for value in np.median(light_pixels, axis=0))
        luminance = self._luminance(background)
        if luminance < 178:
            return None
        return _Bubble(
            box=interior,
            detected=True,
            background=background,
            luminance=luminance,
        )

    def _detect_light_container(
        self,
        pixel_image: Any,
        gray_image: Any,
        source_box: _PixelBox,
        search: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> _Bubble:
        fallback_background = self._sample_background(pixel_image, source_box)
        fallback = _Bubble(
            box=self._clamp_box(search, image_width, image_height),
            detected=False,
            background=fallback_background,
            luminance=self._luminance(fallback_background),
        )
        crop_gray = gray_image[search.top : search.bottom, search.left : search.right]
        crop = pixel_image[search.top : search.bottom, search.left : search.right]
        if crop_gray.size == 0:
            return fallback

        light_threshold = max(175, min(228, int(np.percentile(crop_gray, 65))))
        light = (crop_gray >= light_threshold).astype("uint8") * 255
        scale = min(1.0, 192 / max(light.shape))
        grid_width = max(1, round(light.shape[1] * scale))
        grid_height = max(1, round(light.shape[0] * scale))
        grid_image = Image.fromarray(light, mode="L").resize(
            (grid_width, grid_height), Image.Resampling.BOX
        )
        grid_image = grid_image.filter(ImageFilter.MaxFilter(5)).filter(
            ImageFilter.MinFilter(5)
        )
        grid = np.asarray(grid_image) >= 128

        local_source = _PixelBox(
            max(0, source_box.left - search.left),
            max(0, source_box.top - search.top),
            min(search.width, source_box.right - search.left),
            min(search.height, source_box.bottom - search.top),
        )
        scale_x = grid_width / search.width
        scale_y = grid_height / search.height
        grid_source = _PixelBox(
            max(0, min(grid_width - 1, int(local_source.left * scale_x))),
            max(0, min(grid_height - 1, int(local_source.top * scale_y))),
            max(1, min(grid_width, int(np.ceil(local_source.right * scale_x)))),
            max(1, min(grid_height, int(np.ceil(local_source.bottom * scale_y)))),
        )
        seed_rows, seed_columns = np.nonzero(
            grid[
                grid_source.top : grid_source.bottom,
                grid_source.left : grid_source.right,
            ]
        )
        if not len(seed_rows):
            return fallback
        center_x = (grid_source.left + grid_source.right) / 2
        center_y = (grid_source.top + grid_source.bottom) / 2
        seed_index = min(
            range(len(seed_rows)),
            key=lambda index: (
                grid_source.left + int(seed_columns[index]) - center_x
            )
            ** 2
            + (
                grid_source.top + int(seed_rows[index]) - center_y
            )
            ** 2,
        )
        seed = (
            grid_source.top + int(seed_rows[seed_index]),
            grid_source.left + int(seed_columns[seed_index]),
        )
        queue = deque([seed])
        visited = {seed}
        min_row = max_row = seed[0]
        min_column = max_column = seed[1]
        while queue:
            row, column = queue.popleft()
            min_row, max_row = min(min_row, row), max(max_row, row)
            min_column, max_column = min(min_column, column), max(max_column, column)
            for row_offset in (-1, 0, 1):
                for column_offset in (-1, 0, 1):
                    if row_offset == 0 and column_offset == 0:
                        continue
                    neighbor = (row + row_offset, column + column_offset)
                    if (
                        0 <= neighbor[0] < grid_height
                        and 0 <= neighbor[1] < grid_width
                        and neighbor not in visited
                        and grid[neighbor]
                    ):
                        visited.add(neighbor)
                        queue.append(neighbor)

        local_box = _PixelBox(
            max(0, int(min_column / scale_x)),
            max(0, int(min_row / scale_y)),
            min(search.width, int(np.ceil((max_column + 1) / scale_x))),
            min(search.height, int(np.ceil((max_row + 1) / scale_y))),
        )
        containment = self._intersection(local_box, local_source)
        if containment is None or containment.area / max(1, local_source.area) < 0.65:
            return fallback
        coverage = len(visited) / max(
            1, (max_row - min_row + 1) * (max_column - min_column + 1)
        )
        if coverage < 0.3:
            return fallback
        touches = sum(
            (
                min_column == 0,
                min_row == 0,
                max_column == grid_width - 1,
                max_row == grid_height - 1,
            )
        )
        if touches >= 2 and local_box.area > local_source.area * 4:
            return fallback

        component_gray = crop_gray[
            local_box.top : local_box.bottom, local_box.left : local_box.right
        ]
        component_pixels = crop[
            local_box.top : local_box.bottom, local_box.left : local_box.right
        ]
        light_pixels = component_pixels[component_gray >= light_threshold]
        if light_pixels.size == 0:
            return fallback
        background = tuple(int(value) for value in np.median(light_pixels, axis=0))
        luminance = self._luminance(background)
        color_spread = float(np.mean(np.std(light_pixels, axis=0)))
        if luminance < 178 or color_spread > 42:
            return fallback
        box = _PixelBox(
            max(0, search.left + local_box.left - 1),
            max(0, search.top + local_box.top - 1),
            min(image_width, search.left + local_box.right + 1),
            min(image_height, search.top + local_box.bottom + 1),
        )
        return _Bubble(box=box, detected=True, background=background, luminance=luminance)

    def _create_text_mask(
        self,
        pixel_image: Any,
        gray_image: Any,
        source_box: _PixelBox,
        bubble: _Bubble,
        image_width: int,
        image_height: int,
    ) -> Any:
        if np is None or pixel_image is None or gray_image is None:
            return None
        crop_gray = gray_image[
            source_box.top : source_box.bottom,
            source_box.left : source_box.right,
        ]
        if crop_gray.size == 0:
            return np.zeros((source_box.height, source_box.width), dtype="uint8")
        if bubble.luminance >= 128:
            contrast = np.clip(
                bubble.luminance - crop_gray.astype("float32"), 0, 255
            )
        else:
            contrast = np.clip(
                crop_gray.astype("float32") - bubble.luminance, 0, 255
            )
        contrast_u8 = contrast.astype("uint8")
        positive = contrast_u8[contrast_u8 >= 12]
        if positive.size == 0:
            return np.zeros_like(contrast_u8)
        minimum_contrast = max(24, min(96, int(np.percentile(positive, 60))))
        binary = (contrast_u8 >= minimum_contrast).astype("uint8") * 255

        coverage = np.count_nonzero(binary) / max(1, binary.size)
        if coverage > 0.48:
            stricter = max(
                minimum_contrast + 18,
                min(120, int(np.percentile(positive, 78))),
            )
            binary = (contrast_u8 >= stricter).astype("uint8") * 255

        dilation = max(1, min(4, round(min(source_box.width, source_box.height) * 0.018)))
        dilation = max(dilation, self.inpaint_radius)
        mask_image = Image.fromarray(binary, mode="L")
        mask_image = mask_image.filter(ImageFilter.MaxFilter(3)).filter(
            ImageFilter.MinFilter(3)
        )
        mask_image = mask_image.filter(ImageFilter.MaxFilter(dilation * 2 + 1))
        binary = np.asarray(mask_image).copy()
        if bubble.detected:
            allowed = self._intersection(source_box, bubble.box)
            if allowed is None:
                binary.fill(0)
            else:
                local_allowed = np.zeros_like(binary)
                local_allowed[
                    allowed.top - source_box.top : allowed.bottom - source_box.top,
                    allowed.left - source_box.left : allowed.right - source_box.left,
                ] = 255
                binary = np.bitwise_and(binary, local_allowed)
        return binary

    def _clean_image(
        self,
        original: Image.Image,
        pixel_image: Any,
        plans: list[_RegionPlan],
    ) -> Image.Image:
        canvas = original.copy()
        draw = ImageDraw.Draw(canvas)
        for plan in plans:
            if plan.mask_pixels > 0 and plan.mask is not None:
                mask = Image.fromarray(plan.mask, mode="L")
                replacement = Image.new(
                    "RGB",
                    (plan.source_box.width, plan.source_box.height),
                    plan.bubble.background,
                )
                canvas.paste(
                    replacement,
                    (plan.source_box.left, plan.source_box.top),
                    mask,
                )
            else:
                draw.rectangle(
                    (
                        plan.source_box.left,
                        plan.source_box.top,
                        plan.source_box.right,
                        plan.source_box.bottom,
                    ),
                    fill=plan.bubble.background,
                )
        return canvas

    @staticmethod
    def _draw_fallback_cover(canvas: Image.Image, box: _PixelBox) -> None:
        overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        radius = max(3, min(14, round(min(box.width, box.height) * 0.06)))
        draw.rounded_rectangle(
            (box.left, box.top, box.right, box.bottom),
            radius=radius,
            fill=(255, 255, 255, 235),
            outline=(35, 35, 35, 45),
            width=1,
        )
        canvas.paste(Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB"))

    def _draw_translation(
        self,
        canvas: Image.Image,
        box: _PixelBox,
        text: str,
        detected_bubble: bool,
    ) -> int:
        paragraph = " ".join(str(text).split())
        if not paragraph:
            return self.min_font_size
        draw = ImageDraw.Draw(canvas)
        padding = max(4, min(18, round(min(box.width, box.height) * 0.08)))
        inner = _PixelBox(
            box.left + padding,
            box.top + padding,
            max(box.left + padding + 1, box.right - padding),
            max(box.top + padding + 1, box.bottom - padding),
        )
        font_size, font, lines, spacing = self._fit_text(
            draw, paragraph, inner.width, inner.height
        )
        line_height = self._line_height(font)
        block_height = line_height * len(lines) + spacing * max(0, len(lines) - 1)
        top = inner.top + max(0, (inner.height - block_height) // 2)
        left_aligned = len(lines) >= 4
        for index, line in enumerate(lines):
            line_width = round(draw.textlength(line, font=font))
            left = inner.left if left_aligned else inner.left + max(
                0, (inner.width - line_width) // 2
            )
            draw.text(
                (left, top + index * (line_height + spacing)),
                line,
                font=font,
                fill=(20, 20, 24),
                stroke_width=0 if detected_bubble else 1,
                stroke_fill=(255, 255, 255),
            )
        return font_size

    def _fit_text(
        self,
        draw: ImageDraw.ImageDraw,
        text: str,
        max_width: int,
        max_height: int,
    ) -> tuple[int, ImageFont.ImageFont, list[str], int]:
        upper = max(
            self.min_font_size,
            min(
                self.max_font_size,
                max(self.min_font_size, round(max_height * 0.4)),
                max(self.min_font_size, round(max_width * 0.48)),
            ),
        )
        best: tuple[int, ImageFont.ImageFont, list[str], int] | None = None
        low, high = self.min_font_size, upper
        while low <= high:
            size = (low + high) // 2
            font = self._font(size)
            lines = self._wrap_words(draw, text, font, max_width)
            spacing = max(1, round(size * 0.18))
            if lines is not None and self._lines_height(font, lines, spacing) <= max_height:
                best = (size, font, lines, spacing)
                low = size + 1
            else:
                high = size - 1
        if best is not None:
            return best
        font = self._font(self.min_font_size)
        lines = self._wrap_words(draw, text, font, max_width) or [text]
        return self.min_font_size, font, lines, max(1, round(self.min_font_size * 0.18))

    @staticmethod
    def _wrap_words(
        draw: ImageDraw.ImageDraw,
        text: str,
        font: ImageFont.ImageFont,
        max_width: int,
    ) -> list[str] | None:
        words = text.split()
        if not words:
            return []
        if any(draw.textlength(word, font=font) > max_width for word in words):
            return None
        lines: list[str] = []
        current = words[0]
        for word in words[1:]:
            candidate = f"{current} {word}"
            if draw.textlength(candidate, font=font) <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
        return lines

    @staticmethod
    def _line_height(font: ImageFont.ImageFont) -> int:
        left, top, right, bottom = font.getbbox("Ag")
        return max(1, bottom - top)

    @classmethod
    def _lines_height(
        cls,
        font: ImageFont.ImageFont,
        lines: list[str],
        spacing: int,
    ) -> int:
        return cls._line_height(font) * len(lines) + spacing * max(0, len(lines) - 1)

    def _font(self, size: int) -> ImageFont.ImageFont:
        cached = self._font_cache.get(size)
        if cached is not None:
            return cached
        try:
            font = ImageFont.truetype(self.font_path, size=size)
        except OSError:
            font = ImageFont.load_default(size=size)
        self._font_cache[size] = font
        return font

    @staticmethod
    def _resolve_font(font_path: str | None) -> str:
        if font_path:
            resolved = Path(font_path).expanduser()
            if not resolved.is_file():
                raise ValueError(f"Typesetting font does not exist: {font_path}")
            return str(resolved)
        candidates = [
            Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf",
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return "DejaVuSans.ttf"

    @staticmethod
    def _pixel_box(
        box: BoundingBox,
        image_width: int,
        image_height: int,
    ) -> _PixelBox:
        left = max(0, min(image_width - 1, round(box.x * image_width)))
        top = max(0, min(image_height - 1, round(box.y * image_height)))
        right = max(left + 1, min(image_width, round((box.x + box.width) * image_width)))
        bottom = max(top + 1, min(image_height, round((box.y + box.height) * image_height)))
        return _PixelBox(left, top, right, bottom)

    @staticmethod
    def _normalized_box(
        box: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> BoundingBox:
        return BoundingBox(
            x=box.left / image_width,
            y=box.top / image_height,
            width=box.width / image_width,
            height=box.height / image_height,
        )

    @staticmethod
    def _intersection(first: _PixelBox, second: _PixelBox) -> _PixelBox | None:
        left = max(first.left, second.left)
        top = max(first.top, second.top)
        right = min(first.right, second.right)
        bottom = min(first.bottom, second.bottom)
        if right <= left or bottom <= top:
            return None
        return _PixelBox(left, top, right, bottom)

    @classmethod
    def _sample_background(
        cls,
        pixel_image: Any,
        box: _PixelBox,
    ) -> tuple[int, int, int]:
        if np is None or pixel_image is None:
            return (255, 255, 255)
        crop = pixel_image[box.top : box.bottom, box.left : box.right]
        if crop.size == 0:
            return (255, 255, 255)
        luminance = cls._gray(crop)
        cutoff = np.percentile(luminance, 70)
        samples = crop[luminance >= cutoff]
        if samples.size == 0:
            samples = crop.reshape(-1, 3)
        return tuple(int(value) for value in np.median(samples, axis=0))

    @staticmethod
    def _gray(pixel_image: Any) -> Any:
        if np is None or pixel_image is None:
            return None
        return np.clip(
            pixel_image[..., 0].astype("float32") * 0.299
            + pixel_image[..., 1].astype("float32") * 0.587
            + pixel_image[..., 2].astype("float32") * 0.114,
            0,
            255,
        ).astype("uint8")

    @staticmethod
    def _clamp_box(box: _PixelBox, width: int, height: int) -> _PixelBox:
        return _PixelBox(
            max(0, min(width - 1, box.left)),
            max(0, min(height - 1, box.top)),
            max(1, min(width, box.right)),
            max(1, min(height, box.bottom)),
        )

    @staticmethod
    def _luminance(color: tuple[int, int, int]) -> float:
        red, green, blue = color
        return red * 0.2126 + green * 0.7152 + blue * 0.0722
