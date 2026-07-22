import json
import unittest

from pixiv_translate.translators import OllamaTranslator


def translator() -> OllamaTranslator:
    instance = OllamaTranslator(model="test-model")
    instance._digests["test-model"] = "sha256:test"
    return instance


class OllamaTranslatorTest(unittest.IsolatedAsyncioTestCase):
    def test_fast_request_is_single_structured_page_request(self) -> None:
        instance = translator()
        captured = {}

        def post_json(path, payload):
            captured.update(path=path, payload=payload)
            return {}

        instance._post_json = post_json
        instance._request(["source one", "source two"])

        payload = captured["payload"]
        self.assertEqual(captured["path"], "/api/chat")
        self.assertEqual(payload["keep_alive"], "30m")
        self.assertEqual(payload["options"]["num_ctx"], 2048)
        self.assertEqual(payload["options"]["num_predict"], 256)
        self.assertEqual(len(payload["messages"]), 1)
        self.assertEqual(payload["format"]["required"], ["t"])
        self.assertIn('"w":', payload["messages"][0]["content"])

    async def test_prewarm_uses_the_same_fast_chat_context(self) -> None:
        instance = translator()
        captured = {}

        def post_json(path, payload):
            captured.update(path=path, payload=payload)
            return {"message": {"content": '{"t":[{"i":0,"t":"ready"}]}'}}

        instance._post_json = post_json
        instance._refresh_model_digests = lambda: None
        await instance.prewarm()

        self.assertEqual(captured["path"], "/api/chat")
        self.assertEqual(captured["payload"]["options"]["num_ctx"], 2048)
        self.assertEqual(captured["payload"]["options"]["num_predict"], 256)

    async def test_fast_validated_response_is_restored_to_input_order(self) -> None:
        instance = translator()
        instance._request = lambda _source: {
            "message": {
                "content": json.dumps(
                    {"t": [{"i": 1, "t": "second"}, {"i": 0, "t": "first"}]}
                )
            }
        }
        result = await instance.translate(["one", "two"])
        self.assertEqual(result.texts, ["first", "second"])

    async def test_missing_or_duplicate_fast_region_is_rejected(self) -> None:
        instance = translator()
        for content in (
            '{"t":[{"i":0,"t":"only"}]}',
            '{"t":[{"i":0,"t":"first"},{"i":0,"t":"duplicate"}]}',
        ):
            instance._request = lambda _source, value=content: {
                "message": {"content": value}
            }
            with self.assertRaisesRegex(RuntimeError, "every region ID exactly once"):
                await instance.translate(["one", "two"])

    async def test_quality_uses_official_single_user_template_and_markers(self) -> None:
        instance = translator()
        captured = {}

        def request(source, mode):
            captured["payload"] = instance._quality_payload(source)
            captured["mode"] = mode
            return {"message": {"content": "[1] second\n[0] first"}}

        instance._request = request
        result = await instance.translate(["一", "二"], "quality")

        payload = captured["payload"]
        self.assertEqual(captured["mode"], "quality")
        self.assertEqual(len(payload["messages"]), 1)
        self.assertNotIn("format", payload)
        content = payload["messages"][0]["content"]
        self.assertTrue(
            content.startswith(
                "You are a professional Japanese (ja) to English (en) translator."
            )
        )
        self.assertIn("Produce only the English translation", content)
        self.assertIn("Japanese text into English:\n\n\n[0]", content)
        self.assertEqual(result.texts, ["first", "second"])

    async def test_quality_rejects_missing_or_unmarked_ids(self) -> None:
        instance = translator()
        for content in ("translation without marker", "[0] only"):
            instance._request = lambda _source, _mode, value=content: {
                "message": {"content": value}
            }
            with self.assertRaises(RuntimeError):
                await instance.translate(["one", "two"], "quality")

    async def test_cache_identity_contains_mode_model_and_digest(self) -> None:
        instance = translator()
        identity = await instance.cache_identity("fast")
        self.assertEqual(identity, "fast:test-model@sha256:test")

    async def test_missing_model_has_actionable_pull_command(self) -> None:
        instance = OllamaTranslator(fast_model="missing-fast", quality_model="quality")
        instance._get_json = lambda _path: {"models": []}
        with self.assertRaisesRegex(RuntimeError, "ollama pull missing-fast"):
            await instance.cache_identity("fast")

    def test_non_loopback_url_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            OllamaTranslator(model="test-model", base_url="https://example.com")

    async def test_timings_and_token_throughput_are_exposed(self) -> None:
        instance = translator()
        instance._request = lambda _source: {
            "message": {"content": '{"t":[{"i":0,"t":"translated"}]}'},
            "total_duration": 12_000_000,
            "load_duration": 2_000_000,
            "prompt_eval_duration": 3_000_000,
            "eval_duration": 5_000_000,
            "prompt_eval_count": 21,
            "eval_count": 10,
        }
        result = await instance.translate(["source"])
        self.assertEqual(result.timings.ollama_total_ms, 12)
        self.assertEqual(result.timings.model_load_ms, 2)
        self.assertEqual(result.timings.prompt_tokens, 21)
        self.assertEqual(result.timings.output_tokens, 10)
        self.assertEqual(result.timings.tokens_per_second, 2000)


if __name__ == "__main__":
    unittest.main()
