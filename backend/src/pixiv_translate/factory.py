from .config import Settings
from .glossary import TranslationGlossary
from .ocr import MockTextExtractor, PaddleOcrExtractor
from .pipeline import TranslationPipeline
from .refiners import MangaOcrRefiner
from .rendering import RasterRenderer
from .translators import MockTranslator, OllamaTranslator
from .gemini import GeminiTranslator
from .stage_cache import StageCache
from pathlib import Path


def build_pipeline(settings: Settings) -> TranslationPipeline:
    glossary = TranslationGlossary.from_json_file(settings.glossary_path)
    if settings.ocr_provider == "paddleocr":
        extractor = PaddleOcrExtractor(
            device=settings.ocr_device,
            model_cache_dir=settings.model_cache_dir,
            detection_max_side=settings.ocr_detection_max_side,
            recognition_batch_size=settings.ocr_recognition_batch_size,
            recognition_model=settings.ocr_recognition_model,
        )
    else:
        extractor = MockTextExtractor()

    block_refiner = None
    if settings.manga_ocr_enabled:
        block_refiner = MangaOcrRefiner(
            model_name=settings.manga_ocr_model,
            confidence_threshold=settings.manga_ocr_confidence_threshold,
            padding_ratio=settings.manga_ocr_padding_ratio,
            force_cpu=settings.manga_ocr_force_cpu,
            model_cache_dir=settings.model_cache_dir,
            max_blocks_per_page=settings.manga_ocr_max_blocks_per_page,
            glossary=glossary,
        )

    if settings.translator_provider == "ollama":
        translator = OllamaTranslator(
            model=settings.ollama_model,
            target_language=settings.target_language,
            base_url=settings.ollama_url,
            timeout_seconds=settings.ollama_timeout_seconds,
            keep_alive=settings.ollama_keep_alive,
            prewarm_enabled=settings.ollama_prewarm_enabled,
            glossary=glossary,
        )
    elif settings.translator_provider == "gemini":
        translator = GeminiTranslator(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            timeout_seconds=settings.gemini_timeout_seconds,
            min_request_interval_seconds=settings.gemini_min_request_interval_seconds,
            glossary=glossary,
        )
    else:
        translator = MockTranslator()

    renderer = None
    if settings.raster_rendering_enabled:
        renderer = RasterRenderer(
            font_path=settings.typesetting_font_path,
            inpaint_radius=settings.inpaint_radius,
        )

    pipeline = TranslationPipeline(
        extractor=extractor,
        translator=translator,
        block_refiner=block_refiner,
        renderer=renderer,
        glossary=glossary,
        stage_cache=StageCache(Path(settings.result_cache_dir) / "stages"),
        ocr_namespace=StageCache.key(
            "ocr-v2-pixel-recovery", settings.ocr_provider, settings.ocr_recognition_model,
            settings.ocr_detection_max_side, settings.ocr_recognition_batch_size, settings.ocr_device,
        ),
        page_namespace=StageCache.key(
            "grouping-v1", settings.manga_ocr_enabled, settings.manga_ocr_model,
            settings.manga_ocr_confidence_threshold, settings.manga_ocr_padding_ratio,
            settings.manga_ocr_max_blocks_per_page, settings.target_language, glossary.digest,
        ),
    )
    return pipeline
