from .config import Settings
from .ocr import MockTextExtractor, PaddleOcrExtractor
from .pipeline import TranslationPipeline
from .translators import MockTranslator, OllamaTranslator


def build_pipeline(settings: Settings) -> TranslationPipeline:
    if settings.ocr_provider == "paddleocr":
        extractor = PaddleOcrExtractor(
            device=settings.ocr_device,
            model_cache_dir=settings.model_cache_dir,
        )
    else:
        extractor = MockTextExtractor()

    if settings.translator_provider == "ollama":
        translator = OllamaTranslator(
            model=settings.ollama_model,
            target_language=settings.target_language,
            base_url=settings.ollama_url,
            timeout_seconds=settings.ollama_timeout_seconds,
        )
    else:
        translator = MockTranslator()

    return TranslationPipeline(extractor=extractor, translator=translator)
