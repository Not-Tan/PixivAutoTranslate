import asyncio
import json
import os
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch

import httpx
from PIL import Image

from pixiv_translate.config import Settings
from pixiv_translate.factory import build_pipeline
from pixiv_translate.gemini import GeminiTranslator
from pixiv_translate.glossary import GlossaryEntry, TranslationGlossary
from pixiv_translate.models import BoundingBox, RegionEdit
from pixiv_translate.ocr import OcrExtraction, OcrTimings, RecognizedRegion
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.stage_cache import StageCache
from pixiv_translate.translators import OllamaTranslator


KEY = "test-secret-not-a-real-key"


def reply(items, **kwargs):
    return {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": json.dumps({"translations": items}, ensure_ascii=False)}
        ]}}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20},
        **kwargs,
    }


def entry(i, text):
    return {"id": i, "text": text}


class GeminiTest(unittest.IsolatedAsyncioTestCase):
    def translator(self, **kwargs):
        return GeminiTranslator(KEY, min_request_interval_seconds=0, **kwargs)

    async def test_text_only_payload_key_in_header_and_reordered_ids(self):
        glossary = TranslationGlossary([GlossaryEntry(source="エミリア", target="Emilia")])
        translator = self.translator(glossary=glossary)
        captured = []

        async def post(_client, url, **kwargs):
            captured.append((url, kwargs))
            return httpx.Response(200, json=reply([entry(1, "Hello!"), entry(0, "Emilia")]))

        with patch("pixiv_translate.gemini.httpx.AsyncClient.post", new=post):
            result = await translator.translate(["エミリア", "こんにちは"])
        self.assertEqual(result.texts, ["Emilia", "Hello!"])
        self.assertFalse(result.errors)
        self.assertEqual(len(captured), 1)
        url, request = captured[0]
        self.assertEqual(url, f"{translator.API_ROOT}/gemini-3.8-flash:generateContent")
        self.assertNotIn(KEY, url)
        self.assertEqual(request["headers"], {"x-goog-api-key": KEY})
        payload = request["json"]
        self.assertNotIn(KEY, json.dumps(payload))
        self.assertEqual(set(payload), {"contents", "systemInstruction", "generationConfig"})
        source = json.loads(payload["contents"][0]["parts"][0]["text"])
        self.assertEqual(source, {"regions": [{"id": 0, "source": "エミリア"}, {"id": 1, "source": "こんにちは"}]})
        self.assertIn("エミリア => Emilia", payload["systemInstruction"]["parts"][0]["text"])
        self.assertEqual(result.timings.prompt_tokens, 100)
        self.assertEqual(result.timings.output_tokens, 20)
        self.assertIsNone(result.timings.model_load_ms)
        self.assertIsNone(result.timings.tokens_per_second)
        self.assertNotIn(KEY, result.timings.model_digest)

    async def test_missing_or_duplicate_ids_get_only_one_targeted_repair(self):
        for initial in ([entry(0, "Hello!")], [entry(0, "Hello!"), entry(1, "Yes"), entry(1, "No")]):
            translator = self.translator()
            with patch.object(translator, "_request", side_effect=[reply(initial), reply([entry(1, "Thank you!")])]) as request:
                result = await translator.translate(["こんにちは", "ありがとう"])
            self.assertEqual(result.texts, ["Hello!", "Thank you!"])
            self.assertEqual(result.timings.repair_count, 1)
            self.assertEqual(result.timings.prompt_tokens, 200)
            self.assertEqual(request.await_count, 2)
            self.assertEqual(request.call_args.args[0], [(1, "ありがとう")])

    async def test_failed_repair_keeps_valid_region_and_reports_failed_one(self):
        translator = self.translator()
        with patch.object(translator, "_request", side_effect=[reply([entry(0, "Hello!")]), RuntimeError("Gemini quota reached")]) as request:
            result = await translator.translate(["こんにちは", "ありがとう"])
        self.assertEqual(result.texts, ["Hello!", ""])
        self.assertIn("quota", result.errors[1])
        self.assertEqual(request.await_count, 2)

    async def test_all_invalid_fails_clearly_after_one_repair(self):
        for text in ["エミリア", "□□", "", "Привет"]:
            translator = self.translator()
            with patch.object(translator, "_request", return_value=reply([entry(0, text)])) as request:
                with self.assertRaisesRegex(RuntimeError, "after one repair"):
                    await translator.translate(["こんにちは"])
            self.assertEqual(request.await_count, 2)

    async def test_glossary_and_completeness_failures_are_repaired(self):
        translator = self.translator(glossary=TranslationGlossary([GlossaryEntry("スバル", "Subaru")]))
        for source, bad, good in [
            ("スバルは無事かしら", "Is Sven safe?", "I wonder if Subaru is safe."),
            ("この森は魔獣も出るし女一人じゃ心細かろうて", "Dangerous.", "There are monsters in this forest, and a woman alone must feel uneasy."),
        ]:
            with patch.object(translator, "_request", side_effect=[reply([entry(0, bad)]), reply([entry(0, good)])]):
                result = await translator.translate([source])
            self.assertEqual(result.texts, [good])

    async def test_wrong_ids_types_and_truncation_are_not_assigned(self):
        for items in [[entry(2, "Hello")], [entry("0", "Hello")], [entry(True, "Hello")], [entry(0, None)]]:
            self.assertEqual(GeminiTranslator._parse_regions(reply(items), [0]), {})
        payload = reply([entry(0, "Hello")])
        payload["candidates"][0]["finishReason"] = "MAX_TOKENS"
        self.assertEqual(GeminiTranslator._parse_regions(payload, [0]), {})
        payload["candidates"][0]["finishReason"] = "STOP"
        payload["candidates"][0]["content"]["parts"][0]["text"] = '{"translations":[{"id":0,"id":1,"text":"Hello"}]}'
        self.assertEqual(GeminiTranslator._parse_regions(payload, [0, 1]), {})
        self.assertEqual(GeminiTranslator._parse_regions({"candidates": "invalid"}, [0]), {})

    async def test_safety_block_is_clear_and_not_retried(self):
        translator = self.translator()
        for response in [
            {"promptFeedback": {"blockReason": "SAFETY"}},
            {"candidates": [{"finishReason": "SAFETY"}]},
        ]:
            with patch.object(translator, "_request", return_value=response) as request:
                with self.assertRaisesRegex(RuntimeError, "blocked"):
                    await translator.translate(["こんにちは"])
            self.assertEqual(request.await_count, 1)

    async def test_thoughts_are_not_parsed_as_translations(self):
        response = reply([entry(0, "Hello")])
        response["candidates"][0]["content"]["parts"].insert(0, {"thought": True, "text": "not JSON"})
        self.assertEqual(GeminiTranslator._parse_regions(response, [0]), {0: "Hello"})

    async def test_prewarm_and_cache_identity_do_not_use_api(self):
        translator = self.translator()
        with patch("pixiv_translate.gemini.httpx.AsyncClient.post") as request:
            await translator.prewarm()
            identity = await translator.cache_identity()
            empty = await translator.translate([])
        request.assert_not_called()
        self.assertEqual(empty.texts, [])
        self.assertEqual(identity, await GeminiTranslator("different-key").cache_identity())
        self.assertNotEqual(identity, await GeminiTranslator(KEY, model="gemini-3.5-flash-lite").cache_identity())
        self.assertNotIn(KEY, repr(translator))
        with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
            await GeminiTranslator("").cache_identity()

    async def test_api_errors_are_redacted_bounded_and_actionable(self):
        cases = [(400, "key"), (401, "key"), (403, "key"), (404, "model"), (429, "quota"), (503, "unavailable"), (302, "redirect")]
        for code, hint in cases:
            translator = self.translator()
            with patch("pixiv_translate.gemini.httpx.AsyncClient.post", return_value=httpx.Response(code, text=f"secret {KEY}")) as request:
                with self.assertRaises(RuntimeError) as caught:
                    await translator.translate(["こんにちは"])
                self.assertIn(hint, str(caught.exception).lower())
                self.assertNotIn(KEY, str(caught.exception))
                self.assertEqual(request.await_count, 1)
                if code in {400, 401, 403, 404, 429, 503}:
                    with self.assertRaises(RuntimeError):
                        await translator.translate(["こんにちは"])
                    self.assertEqual(request.await_count, 1)

    async def test_timeout_connection_and_invalid_body_are_safe(self):
        for exc in [httpx.ReadTimeout(KEY), httpx.ConnectError(KEY)]:
            with patch("pixiv_translate.gemini.httpx.AsyncClient.post", side_effect=exc):
                with self.assertRaises(RuntimeError) as caught:
                    await self.translator().translate(["こんにちは"])
            self.assertNotIn(KEY, str(caught.exception))
        with patch("pixiv_translate.gemini.httpx.AsyncClient.post", return_value=httpx.Response(200, text="not JSON")):
            with self.assertRaisesRegex(RuntimeError, "invalid API response"):
                await self.translator().translate(["こんにちは"])

    async def test_hung_request_is_cancelled(self):
        cancelled = asyncio.Event()

        async def hang(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch("pixiv_translate.gemini.httpx.AsyncClient.post", new=hang):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                await self.translator(timeout_seconds=0.05).translate(["こんにちは"])
        self.assertTrue(cancelled.is_set())

    async def test_request_pacing_applies_to_next_request(self):
        translator = GeminiTranslator(KEY, min_request_interval_seconds=12)
        with patch("pixiv_translate.gemini.monotonic", return_value=100), \
             patch("pixiv_translate.gemini.asyncio.sleep") as sleep, \
             patch("pixiv_translate.gemini.httpx.AsyncClient.post", return_value=httpx.Response(200, json=reply([entry(0, "Hello")]))):
            await translator.translate(["こんにちは"])
            await translator.translate(["こんにちは"])
        sleep.assert_awaited_once_with(12)

    async def test_provider_and_model_cache_separation_ocr_reuse_and_correction(self):
        class Extractor:
            calls = 0

            async def extract(self, _image):
                self.calls += 1
                return OcrExtraction(regions=[RecognizedRegion(
                    source_text="こんにちは", bbox=BoundingBox(x=0.1, y=0.1, width=0.4, height=0.1),
                    confidence=0.99, orientation="horizontal",
                )], timings=OcrTimings())

        stream = BytesIO()
        Image.new("RGB", (400, 600), "white").save(stream, format="PNG")
        image = stream.getvalue()
        extractor = Extractor()

        async def progress(*args):
            pass

        with tempfile.TemporaryDirectory() as directory:
            translator = self.translator()
            pipeline = TranslationPipeline(extractor=extractor, translator=translator, stage_cache=StageCache(directory))
            with patch.object(translator, "_request", return_value=reply([entry(0, "Hello!")])) as request:
                first = await pipeline.process(image, "https://i.pximg.net/test.jpg", progress)
                second = await pipeline.process(image, "https://i.pximg.net/test.jpg", progress)
                self.assertEqual(request.await_count, 1)
                self.assertTrue(second.diagnostics.translation_cache_hit)
                self.assertEqual(extractor.calls, 1)
                corrected = await pipeline.revise(image, first, RegionEdit(region_id="region-1", action="retry"), progress)
                self.assertEqual(corrected.diagnostics.translation_prompt_tokens, 100)
            gemini_key = await pipeline.page_key(image)
            alternate = self.translator(model="gemini-3.5-flash-lite")
            pipeline.translator = alternate
            self.assertNotEqual(gemini_key, await pipeline.page_key(image))
            with patch.object(alternate, "_request", return_value=reply([entry(0, "Hello!")])):
                alternate_result = await pipeline.process(image, None, progress)
            self.assertTrue(alternate_result.diagnostics.ocr_cache_hit)
            local = OllamaTranslator()
            local._digest = "test-local-digest"
            pipeline.translator = local
            self.assertNotEqual(gemini_key, await pipeline.page_key(image))


class GeminiSettingsTest(unittest.TestCase):
    def test_settings_and_factory_keep_secret_private(self):
        with patch.dict(os.environ, {"PIXIV_AT_TRANSLATOR_PROVIDER": "gemini", "GEMINI_API_KEY": KEY}, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.translation_model, "gemini-3.8-flash")
        self.assertNotIn(KEY, repr(settings))
        with tempfile.TemporaryDirectory() as directory:
            pipeline = build_pipeline(replace(settings, result_cache_dir=directory))
        self.assertIsInstance(pipeline.translator, GeminiTranslator)
        self.assertEqual(pipeline.translator.glossary.digest, pipeline.glossary.digest)

    def test_bad_configuration_rejected_without_printing_key(self):
        for name, value in [("PIXIV_AT_GEMINI_MODEL", "https://evil.test"), ("PIXIV_AT_GEMINI_TIMEOUT_SECONDS", "nan"),
                            ("PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS", "-1"), ("PIXIV_AT_TARGET_LANGUAGE", "Japanese")]:
            with patch.dict(os.environ, {"PIXIV_AT_TRANSLATOR_PROVIDER": "gemini", "GEMINI_API_KEY": KEY, name: value}, clear=True):
                with self.assertRaises(ValueError) as caught:
                    Settings.from_env()
                self.assertNotIn(KEY, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
