from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr, model_validator

from .protocol import PROTOCOL_VERSION


# Normalized edges come from separately rounded divisions, so a box touching the
# right or bottom image edge can overshoot 1.0 by a few ulps.
_EDGE_ROUNDING_TOLERANCE = 1e-9


def _extent_within_image(origin: float, extent: float) -> float:
    clamped = 1 - origin
    if origin + extent - 1 > _EDGE_ROUNDING_TOLERANCE or clamped <= 0:
        raise ValueError("Bounding box must stay within normalized image bounds.")
    return clamped


class JobStage(StrEnum):
    QUEUED = "queued"
    DETECTING = "detecting"
    RECOGNIZING = "recognizing"
    TRANSLATING = "translating"
    INPAINTING = "inpainting"
    COMPLETED = "completed"
    FAILED = "failed"


class BoundingBox(BaseModel):
    """A rectangle normalized against the source image dimensions."""

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def stays_inside_image(self) -> BoundingBox:
        if self.x + self.width > 1:
            self.width = _extent_within_image(self.x, self.width)
        if self.y + self.height > 1:
            self.height = _extent_within_image(self.y, self.height)
        return self


class TextRegion(BaseModel):
    id: str
    source_bbox: BoundingBox
    overlay_bbox: BoundingBox
    source_text: str
    source_segments: list[str] = Field(default_factory=list)
    source_segment_bboxes: list[BoundingBox] = Field(default_factory=list)
    translated_text: str
    translation_status: Literal["translated", "failed", "edited"] = "translated"
    translation_error: str | None = None
    original_source_text: str | None = None
    confidence: float = Field(ge=0, le=1)
    orientation: Literal["vertical", "horizontal", "unknown"] = "unknown"
    recognition_provider: Literal["mock", "paddleocr", "mangaocr"] = "paddleocr"
    bubble_bbox: BoundingBox | None = None
    cleanup_mode: Literal[
        "none",
        "solid_cover",
        "gradient_cover",
        "inpainted_cover",
        "fallback_cover",
    ] = "none"
    cover_confidence: float | None = Field(default=None, ge=0, le=1)
    covered_pixels: int | None = Field(default=None, ge=0)
    covered_segment_count: int | None = Field(default=None, ge=0)
    typeset_font_size: int | None = Field(default=None, gt=0)


class PerformanceDiagnostics(BaseModel):
    """Wall-clock and provider-reported durations, expressed in milliseconds."""

    cache_hit: bool = False
    ocr_cache_hit: bool = False
    translation_cache_hit: bool = False
    cache_lookup_ms: float | None = Field(default=None, ge=0)
    image_download_ms: float | None = Field(default=None, ge=0)
    image_decode_ms: float | None = Field(default=None, ge=0)
    ocr_model_load_ms: float | None = Field(default=None, ge=0)
    ocr_detection_ms: float | None = Field(default=None, ge=0)
    ocr_detection_input_width: int | None = Field(default=None, gt=0)
    ocr_detection_input_height: int | None = Field(default=None, gt=0)
    ocr_detection_passes: int | None = Field(default=None, ge=1)
    ocr_recognition_ms: float | None = Field(default=None, ge=0)
    ocr_recognition_crops: int | None = Field(default=None, ge=0)
    ocr_recognition_model: str | None = None
    ocr_filtered_blocks: int | None = Field(default=None, ge=0)
    ocr_other_ms: float | None = Field(default=None, ge=0)
    ocr_total_ms: float | None = Field(default=None, ge=0)
    manga_ocr_model_load_ms: float | None = Field(default=None, ge=0)
    manga_ocr_inference_ms: float | None = Field(default=None, ge=0)
    manga_ocr_total_ms: float | None = Field(default=None, ge=0)
    manga_ocr_selected_blocks: int | None = Field(default=None, ge=0)
    manga_ocr_refined_blocks: int | None = Field(default=None, ge=0)
    manga_ocr_fallback_blocks: int | None = Field(default=None, ge=0)
    manga_ocr_error: str | None = None
    translation_total_ms: float | None = Field(default=None, ge=0)
    ollama_total_ms: float | None = Field(default=None, ge=0)
    ollama_model_load_ms: float | None = Field(default=None, ge=0)
    ollama_prompt_eval_ms: float | None = Field(default=None, ge=0)
    ollama_eval_ms: float | None = Field(default=None, ge=0)
    translation_model: str | None = None
    translation_model_digest: str | None = None
    translation_prompt_tokens: int | None = Field(default=None, ge=0)
    translation_output_tokens: int | None = Field(default=None, ge=0)
    translation_tokens_per_second: float | None = Field(default=None, ge=0)
    translation_repair_count: int = Field(default=0, ge=0)
    translation_prime_ms: float | None = Field(default=None, ge=0)
    bubble_detection_ms: float | None = Field(default=None, ge=0)
    text_mask_ms: float | None = Field(default=None, ge=0)
    cleanup_ms: float | None = Field(default=None, ge=0)
    typesetting_ms: float | None = Field(default=None, ge=0)
    raster_encoding_ms: float | None = Field(default=None, ge=0)
    raster_total_ms: float | None = Field(default=None, ge=0)
    rendered_image_bytes: int | None = Field(default=None, ge=0)
    backend_pipeline_ms: float | None = Field(default=None, ge=0)


class TranslationResult(BaseModel):
    image_width: int = Field(gt=0)
    image_height: int = Field(gt=0)
    source_url: str | None = None
    translation_model: str = "mock"
    edit_revision: int = 0
    regions: list[TextRegion]
    rendered_image_available: bool = False
    diagnostics: PerformanceDiagnostics = Field(default_factory=PerformanceDiagnostics)

    _rendered_image_bytes: bytes | None = PrivateAttr(default=None)


class RegionEdit(BaseModel):
    region_id: str = Field(pattern=r"^region-[1-9][0-9]*$")
    action: Literal["retry", "source", "translation"]
    text: str = Field(default="", max_length=8000)

    @model_validator(mode="after")
    def require_text(self) -> RegionEdit:
        self.text = self.text.strip()
        if self.action != "retry" and not self.text:
            raise ValueError("A correction cannot be empty.")
        return self


class JobEvent(BaseModel):
    sequence: int
    stage: JobStage
    message: str
    progress: float = Field(ge=0, le=1)
    payload: dict[str, Any] | None = None


class CacheLookupRequest(BaseModel):
    source_url: str = Field(min_length=1, max_length=4096)
    image_width: int | None = Field(default=None, gt=0, le=100000)
    image_height: int | None = Field(default=None, gt=0, le=100000)

    @model_validator(mode="after")
    def paired_dimensions(self) -> CacheLookupRequest:
        if (self.image_width is None) != (self.image_height is None):
            raise ValueError("Both image dimensions must be supplied together.")
        return self


class JobAccepted(BaseModel):
    protocol_version: Literal[3] = PROTOCOL_VERSION
    id: str
    status_url: str
    events_url: str
    rendered_url: str
    cancel_url: str


class JobSnapshot(BaseModel):
    protocol_version: Literal[3] = PROTOCOL_VERSION
    id: str
    stage: JobStage
    message: str
    progress: float = Field(ge=0, le=1)
    revision: int = Field(ge=1)
    updated_at: datetime
    result: TranslationResult | None = None
    error: str | None = None
