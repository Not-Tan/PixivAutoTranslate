import os
import unittest
from unittest.mock import patch

from pixiv_translate.config import Settings
from pixiv_translate.factory import build_pipeline


class SettingsTest(unittest.TestCase):
    def test_defaults_keep_zero_download_mode(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.ocr_provider, "mock")
        self.assertEqual(settings.translator_provider, "mock")
        self.assertEqual(settings.model_cache_dir, ".models")
        self.assertEqual(settings.ocr_detection_max_side, 1920)
        self.assertEqual(settings.ocr_recognition_batch_size, 8)
        self.assertEqual(settings.ocr_recognition_model, "PP-OCRv5_server_rec")
        self.assertFalse(settings.manga_ocr_enabled)
        self.assertEqual(settings.manga_ocr_model, "kha-white/manga-ocr-base")
        self.assertEqual(settings.manga_ocr_confidence_threshold, 0.78)
        self.assertEqual(settings.manga_ocr_max_blocks_per_page, 4)
        self.assertTrue(settings.glossary_path.endswith("glossary.json"))
        self.assertFalse(settings.raster_rendering_enabled)
        self.assertIsNone(settings.typesetting_font_path)
        self.assertEqual(settings.inpaint_radius, 3)
        self.assertEqual(settings.ollama_keep_alive, "1m")
        self.assertFalse(settings.ollama_prewarm_enabled)
        self.assertEqual(settings.ollama_model, "translategemma:12b-it-q4_K_M")
        self.assertEqual(settings.result_cache_dir, ".cache/results")
        self.assertEqual(settings.result_cache_max_mb, 1024)
        self.assertEqual(settings.log_dir, ".cache/logs")
        self.assertEqual(settings.job_timeout_seconds, 600)

    def test_ollama_model_configures_the_single_translation_model(self) -> None:
        with patch.dict(
            os.environ,
            {
                "PIXIV_AT_TRANSLATOR_PROVIDER": "ollama",
                "PIXIV_AT_OLLAMA_MODEL": "legacy-quality",
            },
            clear=True,
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.ollama_model, "legacy-quality")

    def test_invalid_manga_ocr_boolean_is_rejected(self) -> None:
        with patch.dict(
            os.environ,
            {"PIXIV_AT_MANGA_OCR_ENABLED": "sometimes"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "true or false"):
                Settings.from_env()

    def test_ollama_memory_policy_reaches_the_translator(self) -> None:
        for overrides, expected_prewarm, expected_keep_alive in (
            ({}, False, "1m"),
            ({"PIXIV_AT_OLLAMA_PREWARM_ENABLED": "true", "PIXIV_AT_OLLAMA_KEEP_ALIVE": "2m"}, True, "2m"),
        ):
            with self.subTest(overrides=overrides), patch.dict(
                os.environ, {"PIXIV_AT_TRANSLATOR_PROVIDER": "ollama", **overrides}, clear=True
            ):
                pipeline = build_pipeline(Settings.from_env())
            self.assertEqual(pipeline.translator.model, "translategemma:12b-it-q4_K_M")
            self.assertEqual(pipeline.translator.prewarm_enabled, expected_prewarm)
            self.assertEqual(pipeline.translator.keep_alive, expected_keep_alive)

    def test_invalid_ollama_prewarm_boolean_is_rejected(self) -> None:
        with patch.dict(os.environ, {"PIXIV_AT_OLLAMA_PREWARM_ENABLED": "sometimes"}, clear=True):
            with self.assertRaisesRegex(ValueError, "OLLAMA_PREWARM_ENABLED must be true or false"):
                Settings.from_env()

    def test_manga_ocr_requires_paddle_detection(self) -> None:
        with patch.dict(
            os.environ,
            {
                "PIXIV_AT_MANGA_OCR_ENABLED": "true",
                "PIXIV_AT_OCR_PROVIDER": "mock",
            },
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "requires.*paddleocr"):
                Settings.from_env()

    def test_negative_result_cache_limit_is_rejected(self) -> None:
        with patch.dict(
            os.environ,
            {"PIXIV_AT_RESULT_CACHE_MAX_MB": "-1"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "RESULT_CACHE_MAX_MB"):
                Settings.from_env()

    def test_invalid_inpaint_radius_is_rejected(self) -> None:
        with patch.dict(
            os.environ,
            {"PIXIV_AT_INPAINT_RADIUS": "0"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "INPAINT_RADIUS"):
                Settings.from_env()


if __name__ == "__main__":
    unittest.main()
