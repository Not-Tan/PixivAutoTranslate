from __future__ import annotations

import os
from dataclasses import dataclass


def _choice(name: str, default: str, allowed: set[str]) -> str:
    value = os.getenv(name, default).strip().lower()
    if value not in allowed:
        options = ", ".join(sorted(allowed))
        raise ValueError(f"{name} must be one of: {options}.")
    return value


@dataclass(frozen=True)
class Settings:
    ocr_provider: str
    translator_provider: str
    ocr_device: str
    model_cache_dir: str
    target_language: str
    ollama_url: str
    ollama_model: str
    ollama_timeout_seconds: float
    max_image_mb: int

    @classmethod
    def from_env(cls) -> Settings:
        settings = cls(
            ocr_provider=_choice("PIXIV_AT_OCR_PROVIDER", "mock", {"mock", "paddleocr"}),
            translator_provider=_choice(
                "PIXIV_AT_TRANSLATOR_PROVIDER", "mock", {"mock", "ollama"}
            ),
            ocr_device=os.getenv("PIXIV_AT_OCR_DEVICE", "cpu").strip() or "cpu",
            model_cache_dir=os.getenv("PIXIV_AT_MODEL_CACHE_DIR", ".models").strip()
            or ".models",
            target_language=os.getenv("PIXIV_AT_TARGET_LANGUAGE", "English").strip()
            or "English",
            ollama_url=os.getenv("PIXIV_AT_OLLAMA_URL", "http://127.0.0.1:11434").strip(),
            ollama_model=os.getenv("PIXIV_AT_OLLAMA_MODEL", "").strip(),
            ollama_timeout_seconds=float(os.getenv("PIXIV_AT_OLLAMA_TIMEOUT_SECONDS", "120")),
            max_image_mb=int(os.getenv("PIXIV_AT_MAX_IMAGE_MB", "25")),
        )
        if settings.translator_provider == "ollama" and not settings.ollama_model:
            raise ValueError("PIXIV_AT_OLLAMA_MODEL is required when Ollama translation is enabled.")
        if settings.max_image_mb < 1:
            raise ValueError("PIXIV_AT_MAX_IMAGE_MB must be at least 1.")
        if settings.ollama_timeout_seconds <= 0:
            raise ValueError("PIXIV_AT_OLLAMA_TIMEOUT_SECONDS must be positive.")
        return settings
