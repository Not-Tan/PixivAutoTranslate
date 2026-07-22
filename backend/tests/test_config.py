import os
import unittest
from unittest.mock import patch

from pixiv_translate.config import Settings


class SettingsTest(unittest.TestCase):
    def test_defaults_keep_zero_download_mode(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.ocr_provider, "mock")
        self.assertEqual(settings.translator_provider, "mock")
        self.assertEqual(settings.model_cache_dir, ".models")
        self.assertEqual(settings.ocr_detection_max_side, 1920)
        self.assertEqual(settings.ocr_recognition_batch_size, 8)
        self.assertEqual(settings.ollama_keep_alive, "30m")
        self.assertEqual(settings.result_cache_dir, ".cache/results")

    def test_ollama_requires_model_name(self) -> None:
        with patch.dict(
            os.environ,
            {"PIXIV_AT_TRANSLATOR_PROVIDER": "ollama"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "OLLAMA_MODEL"):
                Settings.from_env()


if __name__ == "__main__":
    unittest.main()
