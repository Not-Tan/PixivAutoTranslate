import json
import unittest

from pixiv_translate.translators import OllamaTranslator


class OllamaTranslatorTest(unittest.IsolatedAsyncioTestCase):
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
