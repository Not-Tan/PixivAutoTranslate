from __future__ import annotations

import os
import multiprocessing
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import perf_counter
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .models import BoundingBox, TextRegion
from .inpainting_worker import telea_inpaint

try:
    import numpy as np
except ImportError:  # pragma: no cover - exercised by the Pillow fallback
    np = None

# Kept as a compatibility export. OpenCV is imported only in an isolated child.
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


@dataclass(frozen=True)
class _TextStyle:
    fill: tuple[int, int, int]
    stroke: tuple[int, int, int]
    outlined: bool


@dataclass
class _CoverPatch:
    box: _PixelBox
    replacement: Image.Image
    alpha: Image.Image
    inpaint_mask: Any
    mode: str
    confidence: float
    covered_pixels: int


@dataclass
class _RegionPlan:
    region: TextRegion
    source_box: _PixelBox
    source_segment_boxes: list[_PixelBox]
    typeset_box: _PixelBox
    bubble: _Bubble
    patches: list[_CoverPatch]
    style: _TextStyle
    font_cap: int | None = None

    @property
    def mask_pixels(self) -> int:
        return sum(patch.covered_pixels for patch in self.patches)

    @property
    def cover_confidence(self) -> float:
        if not self.patches:
            return 0.0
        return sum(patch.confidence for patch in self.patches) / len(self.patches)

    @property
    def cleanup_mode(self) -> str:
        modes = {patch.mode for patch in self.patches}
        for mode in (
            "fallback_cover",
            "inpainted_cover",
            "gradient_cover",
            "solid_cover",
        ):
            if mode in modes:
                return mode
        return "fallback_cover"


class _TeleaInpaintWorker:
    """Single disposable subprocess for bounded native cleanup."""

    def __init__(self, timeout_seconds: float = 2.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._executor: ProcessPoolExecutor | None = None

    def inpaint(self, pixels: Any, mask: Any, radius: int) -> Any:
        if np is None:
            raise RuntimeError("NumPy is required for inpainting.")
        height, width = mask.shape
        if self._executor is None:
            self._executor = ProcessPoolExecutor(
                max_workers=1,
                mp_context=multiprocessing.get_context("spawn"),
            )
        future = self._executor.submit(
            telea_inpaint,
            pixels.astype("uint8", copy=False).tobytes(),
            mask.astype("uint8", copy=False).tobytes(),
            width,
            height,
            radius,
        )
        try:
            output = future.result(timeout=self.timeout_seconds)
        except Exception:
            future.cancel()
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
            raise
        return np.frombuffer(output, dtype="uint8").reshape((height, width, 3)).copy()


class RasterRenderer:
    """Clean source glyphs and draw fitted translations into local text areas."""

    def __init__(
        self,
        font_path: str | None = None,
        inpaint_radius: int = 3,
        min_font_size: int = 7,
        max_font_size: int = 72,
        inpaint_worker: Any | None = None,
        cleanup_timeout_seconds: float = 2.0,
    ) -> None:
        if not 1 <= inpaint_radius <= 15:
            raise ValueError("inpaint_radius must be between 1 and 15.")
        self.font_path = self._resolve_font(font_path)
        self.inpaint_radius = inpaint_radius
        self.min_font_size = min_font_size
        self.max_font_size = max_font_size
        self._inpaint_worker = inpaint_worker or _TeleaInpaintWorker(
            cleanup_timeout_seconds
        )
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
            if region.translation_status == "failed" or not region.translated_text.strip():
                continue
            raw_segment_boxes = [
                self._pixel_box(box, width, height)
                for box in (region.source_segment_bboxes or [region.source_bbox])
            ]
            source_box = raw_segment_boxes[0]
            for segment_box in raw_segment_boxes[1:]:
                source_box = source_box.union(segment_box)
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
            segment_boxes = self._merge_pixel_boxes(
                [
                    self._expand_segment_box(box, width, height)
                    for box in raw_segment_boxes
                ]
            )
            patches = [
                self._build_cover_patch(pixel_image, box, bubble, width, height)
                for box in segment_boxes
            ]
            text_mask_ms += (perf_counter() - started) * 1000
            typeset_box = (
                bubble.box
                if bubble.detected
                else self._compact_typeset_box(
                    source_box,
                    overlay_box,
                    width,
                    height,
                )
            )
            plans.append(
                _RegionPlan(
                    region=region,
                    source_box=source_box,
                    source_segment_boxes=raw_segment_boxes,
                    typeset_box=typeset_box,
                    bubble=bubble,
                    patches=patches,
                    style=self._cover_text_style(patches, bubble),
                    font_cap=(
                        None
                        if bubble.detected
                        else self._free_text_font_cap(raw_segment_boxes, width)
                    ),
                )
            )

        cleanup_started = perf_counter()
        canvas = self._clean_image(original, pixel_image, plans)
        cleanup_ms = (perf_counter() - cleanup_started) * 1000

        typesetting_started = perf_counter()
        updated_regions: list[TextRegion] = []
        for plan in plans:
            font_size = self._draw_translation(
                canvas,
                plan.typeset_box,
                plan.region.translated_text,
                plan.style,
                plan.font_cap,
            )
            updated_regions.append(
                plan.region.model_copy(
                    update={
                        "bubble_bbox": self._normalized_box(
                            plan.typeset_box, width, height
                        ),
                        "cleanup_mode": plan.cleanup_mode,
                        "cover_confidence": plan.cover_confidence,
                        "covered_pixels": plan.mask_pixels,
                        "covered_segment_count": len(plan.source_segment_boxes),
                        "typeset_font_size": font_size,
                    }
                )
            )
        typesetting_ms = (perf_counter() - typesetting_started) * 1000

        # Failed regions keep their original pixels, even if a neighboring
        # successful region's expanded cleanup or English overlaps them.
        updated_by_id = {region.id: region for region in updated_regions}
        for region in regions:
            if region.id not in updated_by_id:
                for box in region.source_segment_bboxes or [region.source_bbox]:
                    pixels = self._expand_segment_box(self._pixel_box(box, width, height), width, height)
                    bounds = (pixels.left, pixels.top, pixels.right, pixels.bottom)
                    canvas.paste(original.crop(bounds), bounds[:2])
                updated_by_id[region.id] = region.model_copy(update={"cleanup_mode": "none", "bubble_bbox": None})
        updated_regions = [updated_by_id[region.id] for region in regions]

        encoding_started = perf_counter()
        output = BytesIO()
        # Pillow's exhaustive PNG optimizer can dominate the entire rendering
        # budget on full-resolution Pixiv pages. Low compression is much faster
        # and the artifact remains local and short-lived in the browser.
        canvas.save(output, format="PNG", compress_level=1)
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
        if not self._container_statistics_are_safe(pixels, interior_gray):
            return None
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
        # A threshold component reaching two search/image boundaries is usually
        # pale artwork, sky, skin, or hair leaking around free-floating text.
        # A genuine clipped bubble is safer as an outlined overlay than as a
        # false cleanup region.
        if touches >= 2:
            return fallback

        component_gray = crop_gray[
            local_box.top : local_box.bottom, local_box.left : local_box.right
        ]
        component_pixels = crop[
            local_box.top : local_box.bottom, local_box.left : local_box.right
        ]
        if not self._container_statistics_are_safe(component_pixels, component_gray):
            return fallback
        light_pixels = component_pixels[component_gray >= light_threshold]
        light_ratio = light_pixels.shape[0] / max(1, local_box.area)
        # Connected white manga glyphs (and pale hair/skin behind them) can
        # resemble a light component after morphological closing. A real
        # bubble/panel interior is predominantly light throughout its bounding
        # area; outlined text floating over artwork is not.
        if light_pixels.size == 0 or light_ratio < 0.58:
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

    @staticmethod
    def _expand_segment_box(
        box: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> _PixelBox:
        # Keep at least the full 4-8 px feather outside the OCR glyph box so
        # every pixel inside the source segment remains fully opaque.
        padding = max(8, min(12, round(min(image_width, image_height) * 0.01)))
        return _PixelBox(
            max(0, box.left - padding),
            max(0, box.top - padding),
            min(image_width, box.right + padding),
            min(image_height, box.bottom + padding),
        )

    @classmethod
    def _merge_pixel_boxes(cls, boxes: list[_PixelBox]) -> list[_PixelBox]:
        """Merge only expanded segment patches that actually overlap."""
        merged: list[_PixelBox] = []
        for candidate in boxes:
            index = next(
                (
                    position
                    for position, existing in enumerate(merged)
                    if cls._intersection(existing, candidate) is not None
                ),
                None,
            )
            if index is None:
                merged.append(candidate)
            else:
                merged[index] = merged[index].union(candidate)
        # A union can bridge a third box, so settle transitive overlaps.
        changed = True
        while changed:
            changed = False
            for first_index in range(len(merged)):
                second_index = next(
                    (
                        index
                        for index in range(first_index + 1, len(merged))
                        if cls._intersection(merged[first_index], merged[index])
                        is not None
                    ),
                    None,
                )
                if second_index is not None:
                    merged[first_index] = merged[first_index].union(
                        merged.pop(second_index)
                    )
                    changed = True
                    break
        return merged

    def _build_cover_patch(
        self,
        pixel_image: Any,
        box: _PixelBox,
        bubble: _Bubble,
        image_width: int,
        image_height: int,
    ) -> _CoverPatch:
        replacement, sampled_mode, confidence = self._fit_local_background(
            pixel_image,
            box,
            bubble.background if bubble.detected else None,
            image_width,
            image_height,
        )
        alpha = self._feathered_cover_alpha(box)
        alpha_pixels = int(
            np.count_nonzero(np.asarray(alpha) >= 128)
        ) if np is not None else box.area
        if bubble.detected:
            return _CoverPatch(
                box=box,
                replacement=replacement,
                alpha=alpha,
                inpaint_mask=None,
                mode="solid_cover",
                confidence=max(0.9, confidence),
                covered_pixels=alpha_pixels,
            )

        mask = self._create_outlined_text_mask(pixel_image, box)
        mask_pixels = int(np.count_nonzero(mask)) if mask is not None else 0
        if self._mask_is_safe(mask_pixels, box, image_width, image_height):
            return _CoverPatch(
                box=box,
                replacement=replacement,
                alpha=alpha,
                inpaint_mask=mask,
                mode="inpainted_cover",
                confidence=min(0.92, max(0.62, confidence)),
                covered_pixels=mask_pixels,
            )
        return _CoverPatch(
            box=box,
            replacement=replacement,
            alpha=alpha,
            inpaint_mask=None,
            mode=sampled_mode,
            confidence=confidence,
            covered_pixels=alpha_pixels,
        )

    def _fit_local_background(
        self,
        pixel_image: Any,
        box: _PixelBox,
        solid_color: tuple[int, int, int] | None,
        image_width: int,
        image_height: int,
    ) -> tuple[Image.Image, str, float]:
        if solid_color is not None:
            return (
                Image.new("RGB", (box.width, box.height), solid_color),
                "solid_cover",
                0.98,
            )
        if np is None or pixel_image is None:
            return (
                Image.new("RGB", (box.width, box.height), (245, 245, 245)),
                "fallback_cover",
                0.1,
            )

        ring_width = max(8, min(24, round(min(box.width, box.height) * 0.22)))
        outer = _PixelBox(
            max(0, box.left - ring_width),
            max(0, box.top - ring_width),
            min(image_width, box.right + ring_width),
            min(image_height, box.bottom + ring_width),
        )
        outer_pixels = pixel_image[outer.top : outer.bottom, outer.left : outer.right]
        ring = np.ones(outer_pixels.shape[:2], dtype=bool)
        ring[
            box.top - outer.top : box.bottom - outer.top,
            box.left - outer.left : box.right - outer.left,
        ] = False
        sample_y, sample_x = np.nonzero(ring)
        samples = outer_pixels[ring].astype("float32")
        if samples.shape[0] < 12:
            color = self._sample_background(pixel_image, box)
            return Image.new("RGB", (box.width, box.height), color), "fallback_cover", 0.15
        if samples.shape[0] > 12000:
            stride = max(1, samples.shape[0] // 12000)
            samples = samples[::stride]
            sample_x = sample_x[::stride]
            sample_y = sample_y[::stride]

        median = np.median(samples, axis=0)
        channel_spread = float(np.mean(np.std(samples, axis=0)))
        if channel_spread <= 5:
            color = tuple(int(value) for value in np.clip(median, 0, 255))
            confidence = min(0.96, 0.78 + (5 - channel_spread) / 30)
            return Image.new("RGB", (box.width, box.height), color), "solid_cover", confidence

        design = np.column_stack(
            (
                sample_x.astype("float32") + outer.left,
                sample_y.astype("float32") + outer.top,
                np.ones(samples.shape[0], dtype="float32"),
            )
        )
        coefficients, *_ = np.linalg.lstsq(design, samples, rcond=None)
        predicted_samples = design @ coefficients
        sample_errors = np.sqrt(
            np.mean((samples - predicted_samples) ** 2, axis=1)
        )
        # Reject glyph/outline pixels that leak into the nominally clean ring,
        # then refit the background plane using its locally consistent colors.
        cutoff = max(10.0, float(np.percentile(sample_errors, 78)))
        inliers = sample_errors <= cutoff
        if np.count_nonzero(inliers) >= 12:
            coefficients, *_ = np.linalg.lstsq(
                design[inliers], samples[inliers], rcond=None
            )
            predicted_samples = design[inliers] @ coefficients
            residual = float(
                np.sqrt(np.mean((samples[inliers] - predicted_samples) ** 2))
            )
        else:
            residual = float(np.sqrt(np.mean(sample_errors**2)))
        target_y, target_x = np.mgrid[box.top : box.bottom, box.left : box.right]
        target_design = np.column_stack(
            (
                target_x.reshape(-1),
                target_y.reshape(-1),
                np.ones(box.area),
            )
        )
        fitted = np.clip(target_design @ coefficients, 0, 255).astype("uint8")
        fitted = fitted.reshape((box.height, box.width, 3))
        if residual <= 36:
            mode = "gradient_cover"
            confidence = max(0.4, min(0.9, 1.0 - residual / 65))
        else:
            # Even a weak plane fully hides the source glyphs and preserves
            # the local hue. Mark it as fallback so difficult art is visible
            # in diagnostics rather than leaving Japanese on the page.
            mode = "fallback_cover"
            confidence = max(0.12, min(0.39, 0.55 - residual / 160))
        return Image.fromarray(fitted, mode="RGB"), mode, confidence

    @staticmethod
    def _feathered_cover_alpha(box: _PixelBox) -> Image.Image:
        feather = max(4, min(8, round(min(box.width, box.height) * 0.10)))
        if np is None:
            return Image.new("L", (box.width, box.height), 255)
        y, x = np.mgrid[0 : box.height, 0 : box.width]
        distance = np.minimum.reduce(
            (x, y, box.width - 1 - x, box.height - 1 - y)
        ).astype("float32")
        alpha = np.clip((distance + 1) / feather, 0, 1) * 255
        return Image.fromarray(alpha.astype("uint8"), mode="L")

    @classmethod
    def _cover_text_style(
        cls,
        patches: list[_CoverPatch],
        bubble: _Bubble,
    ) -> _TextStyle:
        if patches and np is not None:
            samples = np.concatenate(
                [np.asarray(patch.replacement).reshape(-1, 3) for patch in patches],
                axis=0,
            )
            color = tuple(int(value) for value in np.median(samples, axis=0))
            variation = float(np.mean(np.std(samples, axis=0)))
        else:
            color = bubble.background
            variation = 0.0
        if cls._luminance(color) >= 145:
            return _TextStyle((20, 20, 24), (255, 255, 255), variation >= 24)
        return _TextStyle((255, 255, 255), (20, 20, 24), True)

    @staticmethod
    def _free_text_font_cap(segment_boxes: list[_PixelBox], image_width: int) -> int:
        glyph_scale = sorted(box.width for box in segment_boxes)[len(segment_boxes) // 2]
        return max(7, min(round(image_width * 0.055), round(glyph_scale * 1.15)))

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

    def _create_outlined_text_mask(
        self,
        pixel_image: Any,
        source_box: _PixelBox,
    ) -> Any:
        """Mask white glyph cores together with their local dark/colored stroke."""
        if np is None or pixel_image is None:
            return None
        crop = pixel_image[
            source_box.top : source_box.bottom,
            source_box.left : source_box.right,
        ]
        if crop.size == 0:
            return None
        maximum = crop.max(axis=2)
        minimum = crop.min(axis=2)
        chroma = maximum - minimum
        core = (maximum >= 205) & (chroma <= 72)
        ink = (maximum <= 155) | ((chroma >= 58) & (maximum <= 235))
        near_ink = np.asarray(
            Image.fromarray(ink.astype("uint8") * 255, mode="L").filter(
                ImageFilter.MaxFilter(7)
            )
        ) > 0
        core &= near_ink
        radius = max(
            3,
            min(9, round(min(source_box.width, source_box.height) * 0.055) * 2 + 1),
        )
        if radius % 2 == 0:
            radius += 1
        dilated_core = np.asarray(
            Image.fromarray(core.astype("uint8") * 255, mode="L").filter(
                ImageFilter.MaxFilter(radius)
            )
        ) > 0
        outline = dilated_core & ~core & ink
        binary = (core | outline).astype("uint8") * 255
        binary = np.asarray(
            Image.fromarray(binary, mode="L")
            .filter(ImageFilter.MaxFilter(3))
            .filter(ImageFilter.MinFilter(3))
            .filter(ImageFilter.MaxFilter(max(3, self.inpaint_radius * 2 + 1)))
        ).copy()
        return binary

    @staticmethod
    def _mask_is_safe(
        mask_pixels: int,
        source_box: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> bool:
        if mask_pixels < 8:
            return False
        return (
            mask_pixels <= source_box.area * 0.38
            and mask_pixels <= image_width * image_height * 0.08
        )

    @classmethod
    def _compact_typeset_box(
        cls,
        source_box: _PixelBox,
        overlay_box: _PixelBox,
        image_width: int,
        image_height: int,
    ) -> _PixelBox:
        max_height = max(1, round(image_height * 0.58))
        max_width = max(1, round(image_width * 0.30))
        width = min(
            max_width,
            max(source_box.width + round(image_width * 0.035), min(overlay_box.width, max_width)),
        )
        height = min(
            max_height,
            max(source_box.height, min(overlay_box.height, max_height)),
        )
        max_area = image_width * image_height * 0.18
        if width * height > max_area:
            height = max(1, min(height, int(max_area / max(1, width))))

        source_center_x = (source_box.left + source_box.right) / 2
        if source_center_x <= image_width * 0.40:
            central_boundary = max(1, round(image_width * 0.40))
            width = min(width, central_boundary)
            left = max(0, min(source_box.left, overlay_box.left))
            left = min(left, max(0, central_boundary - width))
        elif source_center_x >= image_width * 0.60:
            central_boundary = min(image_width - 1, round(image_width * 0.60))
            width = min(width, image_width - central_boundary)
            left = min(image_width - width, max(source_box.right, overlay_box.right) - width)
            left = max(central_boundary, left)
        elif source_center_x <= image_width / 2:
            left = max(0, min(source_box.left, overlay_box.left))
        else:
            left = min(image_width - width, max(source_box.right, overlay_box.right) - width)
        source_center_y = (source_box.top + source_box.bottom) / 2
        top = round(source_center_y - height / 2)
        top = max(0, min(image_height - height, top))
        return _PixelBox(left, top, left + width, top + height)

    @classmethod
    def _detect_text_style(
        cls,
        pixel_image: Any,
        source_box: _PixelBox,
        detected_bubble: bool,
    ) -> _TextStyle:
        if detected_bubble or np is None or pixel_image is None:
            return _TextStyle((20, 20, 24), (255, 255, 255), False)
        crop = pixel_image[
            source_box.top : source_box.bottom,
            source_box.left : source_box.right,
        ]
        if crop.size == 0:
            return _TextStyle((255, 255, 255), (24, 24, 28), True)
        maximum = crop.max(axis=2)
        minimum = crop.min(axis=2)
        chroma = maximum - minimum
        colored = crop[(chroma >= 55) & (maximum >= 70) & (maximum <= 230)]
        dark = crop[maximum <= 105]
        if colored.shape[0] >= max(8, dark.shape[0] * 0.18):
            stroke = tuple(int(value) for value in np.median(colored, axis=0))
        elif dark.size:
            stroke = tuple(int(value) for value in np.median(dark, axis=0))
        else:
            stroke = (24, 24, 28)
        return _TextStyle((255, 255, 255), stroke, True)

    @staticmethod
    def _container_statistics_are_safe(pixels: Any, gray: Any) -> bool:
        """Reject bright but textured/saturated artwork masquerading as a bubble."""
        if np is None or pixels is None or gray is None or gray.size < 16:
            return False
        maximum = pixels.max(axis=2).astype("float32")
        minimum = pixels.min(axis=2).astype("float32")
        saturation = np.divide(
            maximum - minimum,
            maximum,
            out=np.zeros_like(maximum),
            where=maximum > 0,
        )
        light_values = gray[gray >= np.percentile(gray, 55)]
        if light_values.size < 8:
            return False
        vertical_edges = np.abs(np.diff(gray.astype("int16"), axis=0)) >= 32
        horizontal_edges = np.abs(np.diff(gray.astype("int16"), axis=1)) >= 32
        edge_density = (
            np.count_nonzero(vertical_edges) + np.count_nonzero(horizontal_edges)
        ) / max(1, vertical_edges.size + horizontal_edges.size)
        return (
            float(np.median(saturation)) <= 0.20
            and float(np.std(light_values)) <= 31
            and edge_density <= 0.19
        )

    def _clean_image(
        self,
        original: Image.Image,
        pixel_image: Any,
        plans: list[_RegionPlan],
    ) -> Image.Image:
        canvas = original.copy()
        inpaint_succeeded = False
        if np is not None and pixel_image is not None:
            full_mask = np.zeros(pixel_image.shape[:2], dtype="uint8")
            inpaint_patches: list[_CoverPatch] = []
            for plan in plans:
                for patch in plan.patches:
                    if patch.inpaint_mask is None:
                        continue
                    local = full_mask[
                        patch.box.top : patch.box.bottom,
                        patch.box.left : patch.box.right,
                    ]
                    np.maximum(local, patch.inpaint_mask, out=local)
                    inpaint_patches.append(patch)
            if inpaint_patches and np.count_nonzero(full_mask):
                try:
                    cleaned = self._inpaint_worker.inpaint(
                        pixel_image,
                        full_mask,
                        self.inpaint_radius,
                    )
                    if cleaned.shape != pixel_image.shape:
                        raise RuntimeError("Inpaint worker returned the wrong image shape.")
                    cleaned[full_mask == 0] = pixel_image[full_mask == 0]
                    canvas = Image.fromarray(cleaned.astype("uint8"), mode="RGB")
                    inpaint_succeeded = True
                except Exception:
                    # A matched opaque patch is the deterministic fallback; the
                    # Japanese is never left visible beneath the translation.
                    canvas = original.copy()
                    for patch in inpaint_patches:
                        patch.mode = "fallback_cover"
                        patch.confidence = min(patch.confidence, 0.35)

        for plan in plans:
            for patch in plan.patches:
                if patch.inpaint_mask is not None and inpaint_succeeded:
                    continue
                canvas.paste(
                    patch.replacement,
                    (patch.box.left, patch.box.top),
                    patch.alpha,
                )
        return canvas

    def _draw_translation(
        self,
        canvas: Image.Image,
        box: _PixelBox,
        text: str,
        style: _TextStyle,
        font_cap: int | None = None,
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
            draw, paragraph, inner.width, inner.height, font_cap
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
                fill=style.fill,
                stroke_width=(max(1, round(font_size * 0.11)) if style.outlined else 0),
                stroke_fill=style.stroke,
            )
        return font_size

    def _fit_text(
        self,
        draw: ImageDraw.ImageDraw,
        text: str,
        max_width: int,
        max_height: int,
        font_cap: int | None = None,
    ) -> tuple[int, ImageFont.ImageFont, list[str], int]:
        upper = max(
            self.min_font_size,
            min(
                self.max_font_size,
                font_cap or self.max_font_size,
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
