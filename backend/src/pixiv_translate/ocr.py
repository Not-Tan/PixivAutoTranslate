from __future__ import annotations

import asyncio
import contextvars
import json
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from time import perf_counter
from typing import Literal, Protocol

from PIL import Image

from .models import BoundingBox


Orientation = Literal["vertical", "horizontal", "unknown"]


@dataclass(frozen=True)
class RecognizedRegion:
    bbox: BoundingBox
    source_text: str
    confidence: float
    orientation: Orientation = "unknown"
    source_segments: tuple[str, ...] = ()


@dataclass
class OcrTimings:
    model_load_ms: float = 0.0
    detection_ms: float | None = None
    recognition_ms: float | None = None
    other_ms: float = 0.0
    total_ms: float = 0.0


@dataclass(frozen=True)
class OcrExtraction:
    regions: list[RecognizedRegion]
    timings: OcrTimings


class TextExtractor(Protocol):
    async def extract(self, image: Image.Image) -> OcrExtraction: ...


class MockTextExtractor:
    """Returns one visible region while a real OCR provider is not configured."""

    async def extract(self, image: Image.Image) -> OcrExtraction:
        return OcrExtraction(
            regions=[
                RecognizedRegion(
                    bbox=BoundingBox(x=0.18, y=0.16, width=0.64, height=0.20),
                    source_text="\u30c7\u30e2\u30c6\u30ad\u30b9\u30c8",
                    confidence=0.99,
                    orientation="vertical",
                )
            ],
            timings=OcrTimings(),
        )


_active_ocr_timings: contextvars.ContextVar[OcrTimings | None] = contextvars.ContextVar(
    "active_ocr_timings", default=None
)


class _TimedModel:
    """Measure a PaddleX model iterator while preserving the wrapped interface."""

    def __init__(self, model, timing_field: str) -> None:
        self._model = model
        self._timing_field = timing_field

    def __getattr__(self, name: str):
        return getattr(self._model, name)

    def __call__(self, *args, **kwargs):
        timings = _active_ocr_timings.get()
        if timings is None:
            return self._model(*args, **kwargs)

        started = perf_counter()
        try:
            values = self._model(*args, **kwargs)
        except Exception:
            self._record(timings, perf_counter() - started)
            raise

        def measured_values():
            try:
                yield from values
            finally:
                self._record(timings, perf_counter() - started)

        return measured_values()

    def _record(self, timings: OcrTimings, elapsed_seconds: float) -> None:
        current = getattr(timings, self._timing_field) or 0.0
        setattr(timings, self._timing_field, current + elapsed_seconds * 1000)


class PaddleOcrExtractor:
    """Lazy, CPU-safe adapter for PaddleOCR's combined detection/OCR pipeline."""

    def __init__(self, device: str = "cpu", model_cache_dir: str | None = None) -> None:
        self.device = device
        self.model_cache_dir = model_cache_dir
        self._engine = None
        self._engine_lock = threading.Lock()

    async def extract(self, image: Image.Image) -> OcrExtraction:
        return await asyncio.to_thread(self._extract_sync, image.copy())

    def _extract_sync(self, image: Image.Image) -> OcrExtraction:
        total_started = perf_counter()
        timings = OcrTimings()
        try:
            import numpy as np
        except ImportError as exc:
            raise RuntimeError(
                "PaddleOCR dependencies are missing. Install the backend with the local-ocr extra."
            ) from exc

        engine_was_loaded = self._engine is not None
        model_load_started = perf_counter()
        engine = self._get_engine()
        if not engine_was_loaded:
            timings.model_load_ms = (perf_counter() - model_load_started) * 1000

        token = _active_ocr_timings.set(timings)
        try:
            results = engine.predict(np.asarray(image.convert("RGB")))
        finally:
            _active_ocr_timings.reset(token)

        payloads = [self._json_payload(result) for result in results]
        regions = self.parse_payloads(payloads, image.size)
        timings.total_ms = (perf_counter() - total_started) * 1000
        measured_ms = (
            timings.model_load_ms
            + (timings.detection_ms or 0.0)
            + (timings.recognition_ms or 0.0)
        )
        timings.other_ms = max(0.0, timings.total_ms - measured_ms)
        return OcrExtraction(regions=regions, timings=timings)

    def _get_engine(self):
        if self._engine is not None:
            return self._engine
        with self._engine_lock:
            if self._engine is not None:
                return self._engine
            try:
                if self.model_cache_dir:
                    os.environ.setdefault("PADDLE_PDX_CACHE_HOME", self.model_cache_dir)
                from paddleocr import PaddleOCR
            except ImportError as exc:
                raise RuntimeError(
                    "PaddleOCR is not installed. Run: python -m pip install -e \".[local-ocr]\""
                ) from exc

            self._engine = PaddleOCR(
                text_detection_model_name="PP-OCRv5_mobile_det",
                text_recognition_model_name="PP-OCRv5_mobile_rec",
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                device=self.device,
                engine="onnxruntime",
            )
            self._instrument_stage_models(self._engine)
            return self._engine

    @staticmethod
    def _instrument_stage_models(engine) -> bool:
        """Wrap PaddleX's internal detector/recognizer when the installed API exposes them."""
        paddlex_pipeline = getattr(engine, "paddlex_pipeline", None)
        if paddlex_pipeline is None:
            return False
        pipeline = getattr(paddlex_pipeline, "_pipeline", paddlex_pipeline)
        if not hasattr(pipeline, "text_det_model") or not hasattr(
            pipeline, "text_rec_model"
        ):
            return False
        if not isinstance(pipeline.text_det_model, _TimedModel):
            pipeline.text_det_model = _TimedModel(
                pipeline.text_det_model, "detection_ms"
            )
        if not isinstance(pipeline.text_rec_model, _TimedModel):
            pipeline.text_rec_model = _TimedModel(
                pipeline.text_rec_model, "recognition_ms"
            )
        return True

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
    def parse_payloads(
        cls,
        payloads: list[Mapping],
        image_size: tuple[int, int],
    ) -> list[RecognizedRegion]:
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
                confidence = min(1.0, max(0.0, confidence))
                recognized.append(
                    RecognizedRegion(
                        bbox=normalized,
                        source_text=clean_text,
                        confidence=confidence,
                        orientation=cls._orientation(normalized),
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
    def _orientation(box: BoundingBox) -> Orientation:
        if box.height > box.width * 1.35:
            return "vertical"
        if box.width > box.height * 1.35:
            return "horizontal"
        return "unknown"
