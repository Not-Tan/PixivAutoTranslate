from .config import Settings
from .ocr import MockTextExtractor, PaddleOcrExtractor
from .pipeline import TranslationPipeline
from .translators import MockTranslator, OllamaTranslator


def build_pipeline(settings: Settings) -> TranslationPipeline:
    if settings.ocr_provider == "paddleocr":
        extractor = PaddleOcrExtractor(
            device=settings.ocr_device,
            model_cache_dir=settings.model_cache_dir,
            detection_max_side=settings.ocr_detection_max_side,
            recognition_batch_size=settings.ocr_recognition_batch_size,
        )
    else:
        extractor = MockTextExtractor()

    if settings.translator_provider == "ollama":
        translator = OllamaTranslator(
            model=settings.ollama_model,
            target_language=settings.target_language,
            base_url=settings.ollama_url,
            timeout_seconds=settings.ollama_timeout_seconds,
            keep_alive=settings.ollama_keep_alive,
        )
    else:
        translator = MockTranslator()

    return TranslationPipeline(extractor=extractor, translator=translator)
