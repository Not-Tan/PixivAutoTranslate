from __future__ import annotations

import asyncio
import json
import math
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from time import perf_counter
from typing import Literal, Protocol

from PIL import Image, ImageFilter

from .models import BoundingBox


Orientation = Literal["vertical", "horizontal", "unknown"]
RecognitionProvider = Literal["mock", "paddleocr", "mangaocr"]
DetectionKind = Literal["paddle", "outlined"]


@dataclass(frozen=True)
class RecognizedRegion:
    bbox: BoundingBox
    source_text: str
    confidence: float
    orientation: Orientation = "unknown"
    source_segments: tuple[str, ...] = ()
    source_segment_bboxes: tuple[BoundingBox, ...] = ()
    recognition_provider: RecognitionProvider = "paddleocr"
    detection_kind: DetectionKind = "paddle"
    # A credible detector box with no readable Paddle text is retained for
    # specialist recovery. Its confidence describes detection, not recognition.
    recognition_missing: bool = False


@dataclass(frozen=True)
class DetectedRegion:
    bbox: BoundingBox
    confidence: float
    fallback_text: str | None = None
    kind: DetectionKind = "paddle"


@dataclass
class OcrTimings:
    model_load_ms: float = 0.0
    detection_ms: float | None = None
    recognition_ms: float | None = None
    other_ms: float = 0.0
    total_ms: float = 0.0
    detection_input_width: int | None = None
    detection_input_height: int | None = None
    detection_passes: int | None = None
    recognition_crops: int = 0


@dataclass(frozen=True)
class OcrExtraction:
    regions: list[RecognizedRegion]
    timings: OcrTimings


class TextExtractor(Protocol):
    async def extract(self, image: Image.Image) -> OcrExtraction: ...

    async def prewarm(self) -> None: ...


class MockTextExtractor:
    """Returns one visible region while a real OCR provider is not configured."""

    async def prewarm(self) -> None:
        return None

    async def extract(self, image: Image.Image) -> OcrExtraction:
        return OcrExtraction(
            regions=[
                RecognizedRegion(
                    bbox=BoundingBox(x=0.18, y=0.16, width=0.64, height=0.20),
                    source_text="デモテキスト",
                    confidence=0.99,
                    orientation="vertical",
                    recognition_provider="mock",
                )
            ],
            timings=OcrTimings(),
        )


class PaddleOcrExtractor:
    """Two-stage PaddleOCR adapter optimized for large manga artwork."""

    DETECTION_MODEL = "PP-OCRv5_mobile_det"
    RECOGNITION_MODEL = "PP-OCRv5_server_rec"
    # Outlined manga pages can yield several partial columns while still
    # missing an entire edge dialogue group. Two overlapping high-resolution
    # passes remain cheap on CPU and recover those edge groups.
    SPARSE_DETECTION_LIMIT = 12
    FALLBACK_DETECTION_LONG_SIDE = 1600
    SPARSE_TILE_RANGES = ((0.0, 0.55), (0.45, 1.0))
    DUPLICATE_OVERLAP_RATIO = 0.60

    def __init__(
        self,
        device: str = "cpu",
        model_cache_dir: str | None = None,
        detection_max_side: int = 1920,
        recognition_batch_size: int = 8,
        recognition_model: str = RECOGNITION_MODEL,
    ) -> None:
        if detection_max_side < 1:
            raise ValueError("detection_max_side must be positive.")
        if recognition_batch_size < 1:
            raise ValueError("recognition_batch_size must be positive.")
        self.device = device
        self.model_cache_dir = model_cache_dir
        self.detection_max_side = detection_max_side
        self.recognition_batch_size = recognition_batch_size
        self.recognition_model = recognition_model.strip()
        if not self.recognition_model:
            raise ValueError("recognition_model cannot be empty.")
        self._detector = None
        self._recognizer = None
        self._model_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._warmed = False

    async def prewarm(self) -> None:
        await asyncio.to_thread(self._prewarm_sync)

    async def extract(self, image: Image.Image) -> OcrExtraction:
        return await asyncio.to_thread(self._extract_sync, image.copy())

    def _prewarm_sync(self) -> None:
        with self._inference_lock:
            if self._warmed:
                return
            try:
                import numpy as np
            except ImportError as exc:
                raise RuntimeError(
                    "PaddleOCR dependencies are missing. Install the backend with "
                    "the local-ocr extra."
                ) from exc

            detector, recognizer = self._get_models()
            detection_sample = np.asarray(
                Image.new("RGB", (256, 256), "white")
            )
            recognition_sample = np.asarray(
                Image.new("RGB", (128, 48), "white")
            )
            list(
                detector.predict(
                    input=detection_sample,
                    batch_size=1,
                    limit_side_len=self.detection_max_side,
                    limit_type="max",
                )
            )
            list(recognizer.predict(input=[recognition_sample], batch_size=1))
            self._warmed = True

    def _extract_sync(self, image: Image.Image) -> OcrExtraction:
        with self._inference_lock:
            return self._extract_locked(image)

    def _extract_locked(self, image: Image.Image) -> OcrExtraction:
        total_started = perf_counter()
        timings = OcrTimings()
        try:
            import numpy as np
        except ImportError as exc:
            raise RuntimeError(
                "PaddleOCR dependencies are missing. Install the backend with "
                "the local-ocr extra."
            ) from exc

        models_were_loaded = self._detector is not None and self._recognizer is not None
        model_load_started = perf_counter()
        detector, recognizer = self._get_models()
        if not models_were_loaded:
            timings.model_load_ms = (perf_counter() - model_load_started) * 1000

        rgb_image = image.convert("RGB")
        detection_image = self._resize_for_detection(
            rgb_image, self.detection_max_side
        )
        timings.detection_input_width, timings.detection_input_height = (
            detection_image.size
        )

        detection_started = perf_counter()
        detected = self._detect_regions(
            detector,
            np,
            detection_image,
        )
        timings.detection_passes = 1
        fallback_tiles = self._sparse_detection_fallbacks(
            rgb_image,
            detected,
        )
        for fallback_image, tile_bbox in fallback_tiles:
            tile_detected = self._detect_regions(
                detector,
                np,
                fallback_image,
            )
            fallback_detected = [
                self._map_detection_from_tile(region, tile_bbox)
                for region in tile_detected
            ]
            detected = self._merge_detections(detected, fallback_detected)
            timings.detection_input_width, timings.detection_input_height = (
                fallback_image.size
            )
            timings.detection_passes += 1
        detected = self._merge_detections(
            detected,
            self._outlined_color_detections(rgb_image, np),
        )
        timings.detection_ms = (perf_counter() - detection_started) * 1000
        crops = [self._crop_region(rgb_image, region.bbox) for region in detected]
        timings.recognition_crops = len(crops)

        recognized: list[RecognizedRegion] = []
        recognition_started = perf_counter()
        if crops:
            recognition_results = list(
                recognizer.predict(
                    input=[np.asarray(crop) for crop in crops],
                    batch_size=min(self.recognition_batch_size, len(crops)),
                )
            )
            recognition_payloads = [
                self._json_payload(result) for result in recognition_results
            ]
            recognized = self.parse_recognition_payloads(
                recognition_payloads, detected, rgb_image.size
            )
        timings.recognition_ms = (perf_counter() - recognition_started) * 1000
        timings.total_ms = (perf_counter() - total_started) * 1000
        measured_ms = (
            timings.model_load_ms
            + (timings.detection_ms or 0.0)
            + (timings.recognition_ms or 0.0)
        )
        timings.other_ms = max(0.0, timings.total_ms - measured_ms)
        return OcrExtraction(regions=recognized, timings=timings)

    def _detect_regions(
        self,
        detector,
        numpy_module,
        image: Image.Image,
    ) -> list[DetectedRegion]:
        results = list(
            detector.predict(
                input=numpy_module.asarray(image),
                batch_size=1,
                limit_side_len=self.detection_max_side,
                limit_type="max",
            )
        )
        payloads = [self._json_payload(result) for result in results]
        return self.parse_detection_payloads(payloads, image.size)

    def _sparse_detection_fallbacks(
        self,
        source: Image.Image,
        detected: list[DetectedRegion],
    ) -> list[tuple[Image.Image, BoundingBox]]:
        if len(detected) > self.SPARSE_DETECTION_LIMIT:
            return []
        target_long_side = min(
            self.FALLBACK_DETECTION_LONG_SIDE,
            self.detection_max_side,
        )
        source_width, source_height = source.size
        tiles: list[tuple[Image.Image, BoundingBox]] = []
        for left_ratio, right_ratio in self.SPARSE_TILE_RANGES:
            left = round(left_ratio * source_width)
            right = round(right_ratio * source_width)
            tile = source.crop((left, 0, max(left + 1, right), source_height))
            scale = target_long_side / max(tile.size)
            resized = tuple(max(1, round(side * scale)) for side in tile.size)
            if resized != tile.size:
                tile = tile.resize(resized, Image.Resampling.LANCZOS)
            tiles.append(
                (
                    tile,
                    BoundingBox(
                        x=left_ratio,
                        y=0.0,
                        width=right_ratio - left_ratio,
                        height=1.0,
                    ),
                )
            )
        return tiles

    @staticmethod
    def _outlined_color_detections(
        source: Image.Image,
        numpy_module,
    ) -> list[DetectedRegion]:
        """Recover white-on-purple edge dialogue missed by the mobile detector.

        This is deliberately narrow: only high-evidence white cores immediately
        surrounded by magenta/purple ink in the outer image bands are proposed.
        Paddle remains responsible for recognition, and normal overlap
        deduplication discards proposals it already found.
        """
        pixels = numpy_module.asarray(source.convert("RGB"))
        height, width = pixels.shape[:2]
        maximum = pixels.max(axis=2)
        minimum = pixels.min(axis=2)
        chroma = maximum - minimum
        red = pixels[..., 0].astype("int16")
        green = pixels[..., 1].astype("int16")
        blue = pixels[..., 2].astype("int16")
        white_core = (maximum >= 220) & (chroma <= 45)
        purple_ink = (
            (chroma >= 45)
            & ((blue - green) > 22)
            & ((red - green) > 8)
        )
        near_purple = numpy_module.asarray(
            Image.fromarray(purple_ink.astype("uint8") * 255, mode="L").filter(
                ImageFilter.MaxFilter(7)
            )
        ) > 0
        glyph_core = white_core & near_purple

        proposals: list[DetectedRegion] = []
        band_width = max(1, round(width * 0.36))
        bands = ((0, band_width), (width - band_width, width))
        join_rows = max(5, round(height * 0.03))
        if join_rows % 2 == 0:
            join_rows += 1
        for band_left, band_right in bands:
            band = glyph_core[:, band_left:band_right]
            active_rows = numpy_module.count_nonzero(band, axis=1) >= 2
            joined = numpy_module.convolve(
                active_rows.astype("uint8"),
                numpy_module.ones(join_rows, dtype="uint8"),
                mode="same",
            ) > 0
            transitions = numpy_module.diff(
                numpy_module.concatenate(
                    (
                        numpy_module.array([False]),
                        joined,
                        numpy_module.array([False]),
                    )
                ).astype("int8")
            )
            starts = numpy_module.where(transitions == 1)[0]
            ends = numpy_module.where(transitions == -1)[0]
            for top, bottom in zip(starts, ends, strict=True):
                segment = band[top:bottom]
                core_count = int(numpy_module.count_nonzero(segment))
                if bottom - top < height * 0.08 or core_count < 60:
                    continue
                # A whole outlined dialogue group can contain multiple narrow
                # vertical columns. Passing that full group to Paddle's line
                # recognizer produces an empty or nonsensical result. Split at
                # deep valleys in the horizontal white-core projection so each
                # proposal remains one recognizable vertical line; the pipeline
                # merges those lines back into a style-aware paragraph later.
                column_counts = numpy_module.count_nonzero(segment, axis=0)
                positive_counts = column_counts[column_counts > 0]
                column_ranges: list[tuple[int, int]] = []
                if positive_counts.size:
                    strong_cutoff = max(
                        8,
                        float(numpy_module.median(positive_counts)) * 0.40,
                    )
                    strong_columns = column_counts >= strong_cutoff
                    column_transitions = numpy_module.diff(
                        numpy_module.concatenate(
                            (
                                numpy_module.array([False]),
                                strong_columns,
                                numpy_module.array([False]),
                            )
                        ).astype("int8")
                    )
                    column_starts = numpy_module.where(column_transitions == 1)[0]
                    column_ends = numpy_module.where(column_transitions == -1)[0]
                    column_ranges = [
                        (int(left), int(right))
                        for left, right in zip(
                            column_starts,
                            column_ends,
                            strict=True,
                        )
                        if right - left >= width * 0.02
                        and int(
                            numpy_module.count_nonzero(segment[:, left:right])
                        )
                        >= 60
                    ]

                if not column_ranges:
                    _rows, all_columns = numpy_module.nonzero(segment)
                    column_ranges = [
                        (int(all_columns.min()), int(all_columns.max()) + 1)
                    ]

                for column_left, column_right in column_ranges:
                    column_segment = segment[:, column_left:column_right]
                    rows, columns = numpy_module.nonzero(column_segment)
                    column_core_count = int(rows.size)
                    left = int(columns.min()) + column_left + band_left
                    right = int(columns.max()) + column_left + band_left + 1
                    actual_top = int(rows.min()) + int(top)
                    actual_bottom = int(rows.max()) + int(top) + 1
                    box_width = right - left
                    box_height = actual_bottom - actual_top
                    if (
                        box_width < width * 0.02
                        or box_width > width * 0.36
                        or box_height <= box_width * 1.25
                    ):
                        continue
                    padding_x = max(2, round(width * 0.008))
                    padding_y = max(2, round(height * 0.006))
                    left = max(0, left - padding_x)
                    top_px = max(0, actual_top - padding_y)
                    right = min(width, right + padding_x)
                    bottom_px = min(height, actual_bottom + padding_y)
                    proposals.append(
                        DetectedRegion(
                            bbox=BoundingBox(
                                x=left / width,
                                y=top_px / height,
                                width=(right - left) / width,
                                height=(bottom_px - top_px) / height,
                            ),
                            confidence=min(
                                0.85,
                                0.6
                                + column_core_count
                                / max(1, box_width * box_height),
                            ),
                            fallback_text="?",
                            kind="outlined",
                        )
                    )
        return proposals

    @staticmethod
    def _map_detection_from_tile(
        region: DetectedRegion,
        tile_bbox: BoundingBox,
    ) -> DetectedRegion:
        return DetectedRegion(
            bbox=BoundingBox(
                x=tile_bbox.x + region.bbox.x * tile_bbox.width,
                y=tile_bbox.y + region.bbox.y * tile_bbox.height,
                width=region.bbox.width * tile_bbox.width,
                height=region.bbox.height * tile_bbox.height,
            ),
            confidence=region.confidence,
            fallback_text=region.fallback_text,
            kind=region.kind,
        )

    @classmethod
    def _merge_detections(
        cls,
        primary: list[DetectedRegion],
        fallback: list[DetectedRegion],
    ) -> list[DetectedRegion]:
        merged = list(primary)
        for candidate in fallback:
            duplicate_index = next(
                (
                    index
                    for index, existing in enumerate(merged)
                    if cls._overlap_over_smaller_area(
                        existing.bbox,
                        candidate.bbox,
                    )
                    >= cls.DUPLICATE_OVERLAP_RATIO
                ),
                None,
            )
            if duplicate_index is None:
                merged.append(candidate)
            elif candidate.confidence > merged[duplicate_index].confidence:
                merged[duplicate_index] = candidate
        return merged

    @staticmethod
    def _overlap_over_smaller_area(
        first: BoundingBox,
        second: BoundingBox,
    ) -> float:
        left = max(first.x, second.x)
        top = max(first.y, second.y)
        right = min(first.x + first.width, second.x + second.width)
        bottom = min(first.y + first.height, second.y + second.height)
        intersection = max(0.0, right - left) * max(0.0, bottom - top)
        smaller_area = min(
            first.width * first.height,
            second.width * second.height,
        )
        return intersection / smaller_area if smaller_area > 0 else 0.0

    def _get_models(self):
        if self._detector is not None and self._recognizer is not None:
            return self._detector, self._recognizer
        with self._model_lock:
            if self._detector is not None and self._recognizer is not None:
                return self._detector, self._recognizer
            try:
                if self.model_cache_dir:
                    os.environ.setdefault(
                        "PADDLE_PDX_CACHE_HOME", self.model_cache_dir
                    )
                from paddleocr import TextDetection, TextRecognition
            except ImportError as exc:
                raise RuntimeError(
                    "PaddleOCR is not installed. Run: python -m pip install -e "
                    '".[local-ocr]"'
                ) from exc

            detector = TextDetection(
                model_name=self.DETECTION_MODEL,
                device=self.device,
                engine="onnxruntime",
                limit_side_len=self.detection_max_side,
                limit_type="max",
            )
            recognizer = TextRecognition(
                model_name=self.recognition_model,
                device=self.device,
                engine="onnxruntime",
            )
            self._detector = detector
            self._recognizer = recognizer
            return detector, recognizer

    @staticmethod
    def _resize_for_detection(image: Image.Image, max_side: int) -> Image.Image:
        longest_side = max(image.size)
        if longest_side <= max_side:
            return image.copy()
        scale = max_side / longest_side
        resized = tuple(max(1, round(side * scale)) for side in image.size)
        return image.resize(resized, Image.Resampling.LANCZOS)

    @staticmethod
    def _crop_region(image: Image.Image, bbox: BoundingBox) -> Image.Image:
        width, height = image.size
        left = max(0, math.floor(bbox.x * width))
        top = max(0, math.floor(bbox.y * height))
        right = min(width, math.ceil((bbox.x + bbox.width) * width))
        bottom = min(height, math.ceil((bbox.y + bbox.height) * height))
        crop = image.crop((left, top, max(left + 1, right), max(top + 1, bottom)))
        if crop.height > crop.width * 1.35:
            crop = crop.transpose(Image.Transpose.ROTATE_90)
        return crop

    @staticmethod
    def _json_payload(result) -> Mapping:
        payload = getattr(result, "json", result)
        if callable(payload):
            payload = payload()
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, Mapping):
            raise ValueError("PaddleOCR returned an unsupported result payload.")
        return payload

    @classmethod
    def parse_detection_payloads(
        cls,
        payloads: list[Mapping],
        image_size: tuple[int, int],
    ) -> list[DetectedRegion]:
        image_width, image_height = image_size
        detected: list[DetectedRegion] = []
        for payload in payloads:
            data = payload.get("res", payload)
            polygons = list(data.get("dt_polys", []))
            scores = list(data.get("dt_scores", []))
            for index, polygon in enumerate(polygons):
                points = [list(point) for point in polygon]
                if len(points) < 3 or any(len(point) < 2 for point in points):
                    continue
                xs = [float(point[0]) for point in points]
                ys = [float(point[1]) for point in points]
                normalized = cls._normalize_box(
                    [min(xs), min(ys), max(xs), max(ys)],
                    image_width,
                    image_height,
                )
                if normalized is None:
                    continue
                confidence = float(scores[index]) if index < len(scores) else 0.5
                detected.append(
                    DetectedRegion(
                        bbox=normalized,
                        confidence=min(1.0, max(0.0, confidence)),
                    )
                )
        return detected

    @classmethod
    def parse_recognition_payloads(
        cls,
        payloads: list[Mapping],
        detected: list[DetectedRegion],
        image_size: tuple[int, int],
    ) -> list[RecognizedRegion]:
        recognized: list[RecognizedRegion] = []
        if len(payloads) != len(detected):
            raise ValueError("PaddleOCR returned a different number of readings than detected crops; no text was attached.")
        for payload, detection in zip(payloads, detected, strict=True):
            data = payload.get("res", payload)
            clean_text = str(data.get("rec_text") or "").strip()
            used_fallback = False
            if not clean_text:
                clean_text = detection.fallback_text or ""
                used_fallback = bool(clean_text)
            recognition_missing = not clean_text
            score = (
                detection.confidence
                if used_fallback or recognition_missing
                else float(data.get("rec_score", 0.5))
            )
            confidence = min(
                detection.confidence,
                min(1.0, max(0.0, score)),
            )
            recognized.append(
                RecognizedRegion(
                    bbox=detection.bbox,
                    source_text=clean_text,
                    confidence=confidence,
                    orientation=cls._orientation(detection.bbox, image_size),
                    source_segment_bboxes=(detection.bbox,),
                    detection_kind=detection.kind,
                    recognition_missing=recognition_missing,
                )
            )
        return recognized

    @classmethod
    def parse_payloads(
        cls,
        payloads: list[Mapping],
        image_size: tuple[int, int],
    ) -> list[RecognizedRegion]:
        """Parse legacy combined-pipeline payloads for compatibility and tests."""
        image_width, image_height = image_size
        recognized: list[RecognizedRegion] = []
        for payload in payloads:
            data = payload.get("res", payload)
            texts = list(data.get("rec_texts", []))
            scores = list(data.get("rec_scores", []))
            boxes = list(data.get("rec_boxes", []))
            for index, text in enumerate(texts):
                clean_text = str(text).strip()
                if not clean_text or index >= len(boxes):
                    continue
                box = list(boxes[index])
                if len(box) != 4:
                    continue
                normalized = cls._normalize_box(box, image_width, image_height)
                if normalized is None:
                    continue
                confidence = float(scores[index]) if index < len(scores) else 0.5
                recognized.append(
                    RecognizedRegion(
                        bbox=normalized,
                        source_text=clean_text,
                        confidence=min(1.0, max(0.0, confidence)),
                        orientation=cls._orientation(normalized, image_size),
                        source_segment_bboxes=(normalized,),
                    )
                )
        return recognized

    @staticmethod
    def _normalize_box(
        box: list,
        image_width: int,
        image_height: int,
    ) -> BoundingBox | None:
        x_min, y_min, x_max, y_max = (float(value) for value in box)
        padding = max(2.0, min(image_width, image_height) * 0.004)
        left = max(0.0, min(float(image_width), x_min - padding))
        top = max(0.0, min(float(image_height), y_min - padding))
        right = max(0.0, min(float(image_width), x_max + padding))
        bottom = max(0.0, min(float(image_height), y_max + padding))
        if right - left < 1 or bottom - top < 1:
            return None
        return BoundingBox(
            x=left / image_width,
            y=top / image_height,
            width=(right - left) / image_width,
            height=(bottom - top) / image_height,
        )

    @staticmethod
    def _orientation(box: BoundingBox, image_size: tuple[int, int]) -> Orientation:
        width = box.width * image_size[0]
        height = box.height * image_size[1]
        if height > width * 1.35:
            return "vertical"
        if width > height * 1.35:
            return "horizontal"
        return "unknown"


def is_recovery_candidate(region: RecognizedRegion) -> bool:
    """Bound blank-box recovery so tiny specks/whole-page texture aren't read."""
    return (
        region.recognition_missing
        and region.confidence >= 0.70
        and 0.0005 <= region.bbox.width * region.bbox.height <= 0.25
    )
