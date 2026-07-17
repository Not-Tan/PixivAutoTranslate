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
        self.assertEqual(result, ["first", "second"])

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


if __name__ == "__main__":
    unittest.main()
