import json
import unittest

from pixiv_translate.translators import OllamaTranslator


class OllamaTranslatorTest(unittest.IsolatedAsyncioTestCase):
    def test_chat_request_keeps_model_loaded_for_thirty_minutes(self) -> None:
        translator = OllamaTranslator(model="test-model")
        captured = {}

        def post_json(path, payload):
            captured.update(path=path, payload=payload)
            return {}

        translator._post_json = post_json
        translator._request(["source"])

        self.assertEqual(captured["path"], "/api/chat")
        self.assertEqual(captured["payload"]["keep_alive"], "30m")

    async def test_prewarm_sends_an_empty_generate_request(self) -> None:
        translator = OllamaTranslator(model="test-model", keep_alive="45m")
        captured = {}

        def post_json(path, payload):
            captured.update(path=path, payload=payload)
            return {}

        translator._post_json = post_json
        await translator.prewarm()

        self.assertEqual(captured["path"], "/api/generate")
        self.assertEqual(captured["payload"]["prompt"], "")
        self.assertEqual(captured["payload"]["keep_alive"], "45m")

    async def test_validated_response_is_restored_to_input_order(self) -> None:
        translator = OllamaTranslator(model="test-model")
        translator._request = lambda _source: {
            "message": {
                "content": json.dumps(
                    {
                        "translations": [
                            {"id": 1, "text": "second"},
                            {"id": 0, "text": "first"},
                        ]
                    }
                )
            }
        }
        result = await translator.translate(["one", "two"])
        self.assertEqual(result.texts, ["first", "second"])

    async def test_missing_region_is_rejected(self) -> None:
        translator = OllamaTranslator(model="test-model")
        translator._request = lambda _source: {
            "message": {"content": '{"translations":[{"id":0,"text":"only"}]}' }
        }
        with self.assertRaisesRegex(RuntimeError, "exactly one translation"):
            await translator.translate(["one", "two"])

    async def test_duplicate_region_is_rejected(self) -> None:
        translator = OllamaTranslator(model="test-model")
        translator._request = lambda _source: {
            "message": {
                "content": (
                    '{"translations":['
                    '{"id":0,"text":"first"},'
                    '{"id":0,"text":"duplicate"},'
                    '{"id":1,"text":"second"}'
                    "]}"
                )
            }
        }
        with self.assertRaisesRegex(RuntimeError, "exactly one translation"):
            await translator.translate(["one", "two"])

    def test_non_loopback_url_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            OllamaTranslator(model="test-model", base_url="https://example.com")

    async def test_ollama_nanosecond_timings_are_exposed_as_milliseconds(self) -> None:
        translator = OllamaTranslator(model="test-model")
        translator._request = lambda _source: {
            "message": {
                "content": '{"translations":[{"id":0,"text":"translated"}]}'
            },
            "total_duration": 12_000_000,
            "load_duration": 2_000_000,
            "prompt_eval_duration": 3_000_000,
            "eval_duration": 7_000_000,
        }

        result = await translator.translate(["source"])

        self.assertEqual(result.timings.ollama_total_ms, 12)
        self.assertEqual(result.timings.model_load_ms, 2)
        self.assertEqual(result.timings.prompt_eval_ms, 3)
        self.assertEqual(result.timings.eval_ms, 7)


if __name__ == "__main__":
    unittest.main()
