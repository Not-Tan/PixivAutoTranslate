from __future__ import annotations

import os
import math
import re
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_GLOSSARY_PATH = str(Path(__file__).resolve().parents[2] / "glossary.json")


def _choice(name: str, default: str, allowed: set[str]) -> str:
    value = os.getenv(name, default).strip().lower()
    if value not in allowed:
        options = ", ".join(sorted(allowed))
        raise ValueError(f"{name} must be one of: {options}.")
    return value


def _boolean(name: str, default: bool) -> bool:
    value = os.getenv(name, str(default)).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false.")


@dataclass(frozen=True)
class Settings:
    ocr_provider: str
    translator_provider: str
    ocr_device: str
    model_cache_dir: str
    ocr_detection_max_side: int
    ocr_recognition_batch_size: int
    ocr_recognition_model: str
    manga_ocr_enabled: bool
    manga_ocr_model: str
    manga_ocr_force_cpu: bool
    manga_ocr_confidence_threshold: float
    manga_ocr_padding_ratio: float
    manga_ocr_max_blocks_per_page: int
    glossary_path: str | None
    raster_rendering_enabled: bool
    typesetting_font_path: str | None
    inpaint_radius: int
    target_language: str
    ollama_url: str
    ollama_model: str
    ollama_timeout_seconds: float
    ollama_keep_alive: str
    result_cache_dir: str
    result_cache_max_mb: int
    log_dir: str
    job_timeout_seconds: float
    max_image_mb: int
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-3.8-flash"
    gemini_timeout_seconds: float = 90
    gemini_min_request_interval_seconds: float = 12
    ollama_prewarm_enabled: bool = False

    @property
    def translation_model(self) -> str:
        if self.translator_provider == "gemini":
            return self.gemini_model
        return self.ollama_model if self.translator_provider == "ollama" else "mock"

    @classmethod
    def from_env(cls) -> Settings:
        settings = cls(
            ocr_provider=_choice("PIXIV_AT_OCR_PROVIDER", "mock", {"mock", "paddleocr"}),
            translator_provider=_choice(
                "PIXIV_AT_TRANSLATOR_PROVIDER", "mock", {"mock", "ollama", "gemini"}
            ),
            ocr_device=os.getenv("PIXIV_AT_OCR_DEVICE", "cpu").strip() or "cpu",
            model_cache_dir=os.getenv("PIXIV_AT_MODEL_CACHE_DIR", ".models").strip()
            or ".models",
            ocr_detection_max_side=int(
                os.getenv("PIXIV_AT_OCR_DETECTION_MAX_SIDE", "1920")
            ),
            ocr_recognition_batch_size=int(
                os.getenv("PIXIV_AT_OCR_RECOGNITION_BATCH_SIZE", "8")
            ),
            ocr_recognition_model=os.getenv(
                "PIXIV_AT_OCR_RECOGNITION_MODEL", "PP-OCRv5_server_rec"
            ).strip()
            or "PP-OCRv5_server_rec",
            manga_ocr_enabled=_boolean("PIXIV_AT_MANGA_OCR_ENABLED", False),
            manga_ocr_model=os.getenv(
                "PIXIV_AT_MANGA_OCR_MODEL", "kha-white/manga-ocr-base"
            ).strip()
            or "kha-white/manga-ocr-base",
            manga_ocr_force_cpu=_boolean("PIXIV_AT_MANGA_OCR_FORCE_CPU", False),
            manga_ocr_confidence_threshold=float(
                os.getenv("PIXIV_AT_MANGA_OCR_CONFIDENCE_THRESHOLD", "0.78")
            ),
            manga_ocr_padding_ratio=float(
                os.getenv("PIXIV_AT_MANGA_OCR_PADDING_RATIO", "0.01")
            ),
            manga_ocr_max_blocks_per_page=int(
                os.getenv("PIXIV_AT_MANGA_OCR_MAX_BLOCKS_PER_PAGE", "4")
            ),
            glossary_path=(
                os.getenv("PIXIV_AT_GLOSSARY_PATH", DEFAULT_GLOSSARY_PATH).strip()
                or None
            ),
            raster_rendering_enabled=_boolean(
                "PIXIV_AT_RASTER_RENDERING_ENABLED", False
            ),
            typesetting_font_path=(
                os.getenv("PIXIV_AT_TYPESETTING_FONT_PATH", "").strip() or None
            ),
            inpaint_radius=int(os.getenv("PIXIV_AT_INPAINT_RADIUS", "3")),
            target_language=os.getenv("PIXIV_AT_TARGET_LANGUAGE", "English").strip()
            or "English",
            ollama_url=os.getenv("PIXIV_AT_OLLAMA_URL", "http://127.0.0.1:11434").strip(),
            ollama_model=os.getenv(
                "PIXIV_AT_OLLAMA_MODEL",
                os.getenv(
                    "PIXIV_AT_OLLAMA_QUALITY_MODEL",
                    "translategemma:12b-it-q4_K_M",
                ),
            ).strip()
            or "translategemma:12b-it-q4_K_M",
            ollama_timeout_seconds=float(
                os.getenv("PIXIV_AT_OLLAMA_TIMEOUT_SECONDS", "300")
            ),
            ollama_keep_alive=os.getenv("PIXIV_AT_OLLAMA_KEEP_ALIVE", "1m").strip(),
            ollama_prewarm_enabled=_boolean("PIXIV_AT_OLLAMA_PREWARM_ENABLED", False),
            result_cache_dir=os.getenv(
                "PIXIV_AT_RESULT_CACHE_DIR", ".cache/results"
            ).strip()
            or ".cache/results",
            result_cache_max_mb=int(
                os.getenv("PIXIV_AT_RESULT_CACHE_MAX_MB", "1024")
            ),
            log_dir=os.getenv("PIXIV_AT_LOG_DIR", ".cache/logs").strip()
            or ".cache/logs",
            job_timeout_seconds=float(
                os.getenv("PIXIV_AT_JOB_TIMEOUT_SECONDS", "600")
            ),
            max_image_mb=int(os.getenv("PIXIV_AT_MAX_IMAGE_MB", "25")),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("PIXIV_AT_GEMINI_MODEL", "gemini-3.8-flash").strip(),
            gemini_timeout_seconds=float(os.getenv("PIXIV_AT_GEMINI_TIMEOUT_SECONDS", "90")),
            gemini_min_request_interval_seconds=float(
                os.getenv("PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS", "12")
            ),
        )
        if not re.fullmatch(r"gemini-[A-Za-z0-9._-]+", settings.gemini_model):
            raise ValueError("PIXIV_AT_GEMINI_MODEL must be a Gemini model ID, not a URL.")
        if not math.isfinite(settings.gemini_timeout_seconds) or not 1 <= settings.gemini_timeout_seconds <= 180:
            raise ValueError("PIXIV_AT_GEMINI_TIMEOUT_SECONDS must be between 1 and 180.")
        if not math.isfinite(settings.gemini_min_request_interval_seconds) or not 0 <= settings.gemini_min_request_interval_seconds <= 300:
            raise ValueError("PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS must be between 0 and 300.")
        if settings.translator_provider == "gemini" and settings.target_language.lower() != "english":
            raise ValueError("The Gemini provider currently supports PIXIV_AT_TARGET_LANGUAGE=English only.")
        if settings.max_image_mb < 1:
            raise ValueError("PIXIV_AT_MAX_IMAGE_MB must be at least 1.")
        if settings.result_cache_max_mb < 0:
            raise ValueError(
                "PIXIV_AT_RESULT_CACHE_MAX_MB must be 0 (no limit) or positive."
            )
        if settings.ollama_timeout_seconds <= 0:
            raise ValueError("PIXIV_AT_OLLAMA_TIMEOUT_SECONDS must be positive.")
        if settings.job_timeout_seconds <= 0:
            raise ValueError("PIXIV_AT_JOB_TIMEOUT_SECONDS must be positive.")
        if not 512 <= settings.ocr_detection_max_side <= 4096:
            raise ValueError(
                "PIXIV_AT_OCR_DETECTION_MAX_SIDE must be between 512 and 4096."
            )
        if not 1 <= settings.ocr_recognition_batch_size <= 64:
            raise ValueError(
                "PIXIV_AT_OCR_RECOGNITION_BATCH_SIZE must be between 1 and 64."
            )
        if not 0 <= settings.manga_ocr_confidence_threshold <= 1:
            raise ValueError(
                "PIXIV_AT_MANGA_OCR_CONFIDENCE_THRESHOLD must be between 0 and 1."
            )
        if not 0 <= settings.manga_ocr_padding_ratio <= 0.1:
            raise ValueError(
                "PIXIV_AT_MANGA_OCR_PADDING_RATIO must be between 0 and 0.1."
            )
        if not 1 <= settings.manga_ocr_max_blocks_per_page <= 16:
            raise ValueError(
                "PIXIV_AT_MANGA_OCR_MAX_BLOCKS_PER_PAGE must be between 1 and 16."
            )
        if settings.manga_ocr_enabled and settings.ocr_provider != "paddleocr":
            raise ValueError(
                "PIXIV_AT_MANGA_OCR_ENABLED requires "
                "PIXIV_AT_OCR_PROVIDER=paddleocr."
            )
        if not 1 <= settings.inpaint_radius <= 15:
            raise ValueError("PIXIV_AT_INPAINT_RADIUS must be between 1 and 15.")
        if not settings.ollama_keep_alive:
            raise ValueError("PIXIV_AT_OLLAMA_KEEP_ALIVE cannot be empty.")
        return settings
