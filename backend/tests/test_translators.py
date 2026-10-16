import unittest
from unittest.mock import patch

from pixiv_translate.glossary import GlossaryEntry, TranslationGlossary
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.translators import OllamaTranslator


MODEL = "translategemma:12b-it-q4_K_M"
FOREST = "\u68ee"
EMILIA = "\u30a8\u30df\u30ea\u30a2"


def translator() -> OllamaTranslator:
    instance = OllamaTranslator(model=MODEL)
    instance._digest = "sha256:test"
    return instance


def response(content: str, **timings) -> dict:
    return {"message": {"content": content}, **timings}


class OllamaTranslatorTest(unittest.IsolatedAsyncioTestCase):
    def test_quality_payload_is_single_user_and_clause_preserving(self) -> None:
        instance = translator()

        payload = instance._quality_payload([(0, "\u68ee\u306f\u5371\u967a\u3060"), (1, EMILIA)])

        self.assertEqual(payload["model"], MODEL)
        self.assertEqual(payload["keep_alive"], "1m")
        self.assertEqual(len(payload["messages"]), 1)
        self.assertEqual(payload["messages"][0]["role"], "user")
        prompt = payload["messages"][0]["content"]
        self.assertIn("\n\n\n[0] \u68ee\u306f\u5371\u967a\u3060", prompt)
        self.assertIn(f"[1] {EMILIA}", prompt)
        self.assertIn("every clause", prompt)
        self.assertIn("Do not summarize", prompt)
        self.assertNotIn("system", payload)

    async def test_complete_marked_output_is_restored_to_input_order(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            return_value=response("[0] The forest is dangerous.\n[1] Emilia."),
        ):
            output = await instance.translate(["\u68ee\u306f\u5371\u967a\u3060", EMILIA])

        self.assertEqual(output.texts, ["The forest is dangerous.", "Emilia."])
        self.assertEqual(output.timings.repair_count, 0)

    async def test_omitted_clause_is_repaired_once(self) -> None:
        instance = translator()
        source = "\u3053\u306e\u68ee\u306f\u5371\u967a\u3067\u6fc3\u3044\u9727\u3082\u51fa\u308b"
        with patch.object(
            instance,
            "_request",
            side_effect=[
                response("[0] Dangerous."),
                response("[0] This forest is dangerous, and thick fog also forms."),
            ],
        ) as request:
            output = await instance.translate([source])

        self.assertEqual(request.call_count, 2)
        self.assertEqual(output.timings.repair_count, 1)
        self.assertIn("thick fog", output.texts[0])
        self.assertTrue(request.call_args_list[1].args[1])

    async def test_sound_effects_and_drawn_out_cries_need_no_repair(self) -> None:
        for source, english in (
            ("ドドドドドドドドドドドド", "Dododododododo"),
            ("うわあああああああああ", "Waaaaaah!"),
            ("あああああああああああああああっ！！", "Aaaaaaaaaah!!"),
            ("ドキドキドキドキ", "Thump thump"),
        ):
            with self.subTest(source=source):
                instance = translator()
                with patch.object(
                    instance, "_request", return_value=response(f"[0] {english}")
                ) as request:
                    output = await instance.translate([source])

                self.assertEqual(output.texts, [english])
                self.assertEqual(request.call_count, 1)

    async def test_full_width_latin_output_is_normalized_and_accepted(self) -> None:
        instance = translator()
        with patch.object(
            instance, "_request", return_value=response("［0］ ＯＫ！")
        ) as request:
            output = await instance.translate(["オーケー！"])

        self.assertEqual(output.texts, ["OK!"])
        self.assertEqual(request.call_count, 1)

    async def test_japanese_or_tofu_after_recovery_fails_clearly(self) -> None:
        for bad in (
            "[0] \u68ee is dangerous",
            "[0] The \u25a1 forest",
            "[0] The \ufffd is dangerous",
        ):
            with self.subTest(bad=bad):
                instance = translator()
                with patch.object(instance, "_request", return_value=response(bad)):
                    output = await instance.translate(["\u5371\u967a\u306a\u68ee"])
                    self.assertEqual(output.texts, [""])
                    self.assertIn("invalid English", output.errors[0])

    async def test_wrong_batch_marker_recovers_with_isolated_plain_output(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            side_effect=[
                response("[1] Wrong marker."),
                response("[1] Still the wrong marker."),
                response("Translation: The forest."),
            ],
        ) as request:
            output = await instance.translate([FOREST])

        self.assertEqual(output.texts, ["The forest."])
        self.assertEqual(output.timings.repair_count, 2)
        self.assertEqual(request.call_count, 3)

    async def test_failed_region_keeps_its_successful_neighbor(self) -> None:
        instance = translator()
        with patch.object(instance, "_request", side_effect=[
            response("[0] The forest is dangerous.\n[1] エミリア"),
            response("[1] エミリア"), response("[1] エミリア"),
        ]):
            output = await instance.translate([FOREST, EMILIA])
        self.assertEqual(output.texts, ["The forest is dangerous.", ""])
        self.assertEqual(set(output.errors), {1})

    async def test_repair_connection_failure_preserves_valid_regions(self) -> None:
        instance = translator()
        with patch.object(instance, "_request", side_effect=[
            response("[0] The forest is dangerous."), RuntimeError("Ollama unavailable"),
        ]) as request:
            output = await instance.translate([FOREST, EMILIA])
        self.assertEqual(output.texts, ["The forest is dangerous.", ""])
        self.assertEqual(output.errors[1], "Ollama unavailable")
        self.assertEqual(request.call_count, 2)

    async def test_single_region_plain_output_is_unambiguous(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            return_value=response("Translation: The forest."),
        ) as request:
            output = await instance.translate([FOREST])

        self.assertEqual(output.texts, ["The forest."])
        self.assertEqual(output.timings.repair_count, 0)
        self.assertEqual(request.call_count, 1)

    async def test_partial_page_output_keeps_valid_regions(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            side_effect=[
                response(
                    "[0] The forest is dangerous.\n"
                    "[2] I need to find my companions."
                ),
                response("[1] Thick fog forms after sunset."),
            ],
        ) as request:
            output = await instance.translate(
                [FOREST, "\u9727", "\u4ef2\u9593\u3092\u63a2\u3059"]
            )

        self.assertEqual(
            output.texts,
            [
                "The forest is dangerous.",
                "Thick fog forms after sunset.",
                "I need to find my companions.",
            ],
        )
        self.assertEqual(output.timings.repair_count, 1)
        self.assertEqual(
            request.call_args_list[1].args[0],
            [(1, "\u9727")],
        )

    async def test_one_missing_region_accepts_plain_batch_repair(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            side_effect=[
                response("[0] The forest is dangerous."),
                response("English: Thick fog forms after sunset."),
            ],
        ) as request:
            output = await instance.translate([FOREST, "\u9727"])

        self.assertEqual(
            output.texts,
            ["The forest is dangerous.", "Thick fog forms after sunset."],
        )
        self.assertEqual(output.timings.repair_count, 1)
        self.assertEqual(request.call_count, 2)

    async def test_isolated_wrong_marker_still_fails_without_guessing(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            side_effect=[
                response("[1] Wrong initial marker."),
                response("[1] Wrong marker."),
                response("[1] Still the wrong marker."),
            ],
        ):
            output = await instance.translate([FOREST])
            self.assertEqual(output.texts, [""])
            self.assertIn(0, output.errors)

    async def test_fenced_markers_and_colons_are_accepted(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            return_value=response(
                "```text\n[0]: The forest is dangerous.\n"
                "\u30101\u3011: Emilia is safe.\n```"
            ),
        ):
            output = await instance.translate([FOREST, EMILIA])

        self.assertEqual(
            output.texts,
            ["The forest is dangerous.", "Emilia is safe."],
        )

    async def test_cache_identity_contains_model_digest(self) -> None:
        instance = translator()
        self.assertEqual(
            await instance.cache_identity(),
            f"{MODEL}@sha256:test|glossary:{instance.glossary.digest}",
        )

    async def test_missing_model_has_actionable_pull_command(self) -> None:
        instance = OllamaTranslator(model="missing-gemma")
        with patch.object(instance, "_get_json", return_value={"models": []}):
            with self.assertRaisesRegex(RuntimeError, "ollama pull missing-gemma"):
                await instance.cache_identity()

    async def test_translation_does_not_mask_an_ollama_provider_error(self) -> None:
        instance = translator()
        with patch.object(
            instance,
            "_request",
            side_effect=RuntimeError(
                f'Ollama model "{MODEL}" is not installed. '
                f"Run: ollama pull {MODEL}"
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, f"ollama pull {MODEL}"):
                await instance.translate([FOREST])

    async def test_default_startup_keeps_ocr_warm_without_contacting_ollama(self) -> None:
        instance = OllamaTranslator(model=MODEL)
        pipeline = TranslationPipeline(translator=instance)
        with patch.object(instance, "_open_json") as request, patch.object(
            pipeline.extractor, "prewarm"
        ) as ocr_prewarm:
            status = await pipeline.prewarm()
        ocr_prewarm.assert_awaited_once()
        request.assert_not_called()
        self.assertEqual(status["ocr"], "ready")
        self.assertEqual(status["translator"], "on-demand (startup warmup disabled)")
        self.assertIsNone(instance._digest)

    async def test_cache_identity_and_empty_page_only_read_metadata(self) -> None:
        instance = OllamaTranslator(model=MODEL)
        with patch.object(
            instance, "_get_json", return_value={"models": [{"name": MODEL, "digest": "sha256:test"}]}
        ) as get, patch.object(instance, "_post_json", return_value={"template": "{{ .Prompt }}"}) as post:
            identity = await instance.cache_identity()
            empty = await instance.translate([])
        get.assert_called_once_with("/api/tags")
        post.assert_called_once_with("/api/show", {"model": MODEL})
        self.assertEqual(identity, f"{MODEL}@sha256:test|glossary:{instance.glossary.digest}")
        self.assertEqual(empty.texts, [])

    async def test_opt_in_prewarm_uses_translate_gemma_context(self) -> None:
        instance = OllamaTranslator(model=MODEL, prewarm_enabled=True)
        captured = []

        def fake_post(_path, payload):
            captured.append(payload)
            return response("[0] Ready")

        with patch.object(instance, "_post_json", side_effect=fake_post), patch.object(
            instance,
            "_refresh_model_info",
        ):
            await instance.prewarm()

        self.assertEqual(captured[0]["options"]["num_ctx"], instance.CONTEXT)
        self.assertEqual(captured[0]["keep_alive"], "1m")
        self.assertEqual(captured[0]["model"], MODEL)
        self.assertEqual(instance.prewarm_status, "ready")

    def test_every_prompt_begins_with_the_reusable_instructions(self) -> None:
        subaru = "スバル"
        glossary = TranslationGlossary([GlossaryEntry(subaru, "Subaru")])
        instance = OllamaTranslator(model=MODEL, glossary=glossary)
        instructions = instance._instructions()

        page = instance._quality_payload([(0, FOREST)])["messages"][0]["content"]
        self.assertEqual(
            page,
            f"{instructions} Please translate the following Japanese text into "
            f"English:\n\n\n[0] {FOREST}",
        )
        for items, repair in (([(0, FOREST)], True), ([(0, subaru)], False)):
            with self.subTest(repair=repair):
                prompt = instance._quality_payload(items, repair=repair)
                self.assertTrue(
                    prompt["messages"][0]["content"].startswith(f"{instructions} ")
                )

    async def test_each_page_primes_the_instructions_before_translating(self) -> None:
        instance = translator()
        instance._instruction_header = "<start_of_turn>user\n"
        calls = []

        def fake_post(path, payload):
            calls.append((path, payload))
            if path == "/api/generate":
                return {"response": ""}
            return response("[0] The forest.")

        with patch.object(instance, "_post_json", side_effect=fake_post):
            output = await instance.translate([FOREST])

        self.assertEqual([path for path, _payload in calls], ["/api/generate", "/api/chat"])
        prime = calls[0][1]
        self.assertTrue(prime["raw"])
        self.assertEqual(
            prime["prompt"], f"<start_of_turn>user\n{instance._instructions()}"
        )
        self.assertEqual(prime["options"]["num_predict"], 1)
        self.assertEqual(prime["options"]["num_ctx"], instance.CONTEXT)
        self.assertEqual(prime["keep_alive"], "1m")
        self.assertEqual(calls[1][1]["keep_alive"], "1m")
        self.assertEqual(output.texts, ["The forest."])
        self.assertIsNotNone(output.timings.prime_ms)

    async def test_batch_and_isolated_repairs_keep_the_one_minute_idle_policy(self) -> None:
        instance = translator()
        with patch.object(instance, "_post_json", side_effect=[
            response("[0] The forest."),
            response("[9] Wrong marker."),
            response("[1] Emilia."),
        ]) as post:
            output = await instance.translate([FOREST, EMILIA])
        self.assertEqual(output.texts, ["The forest.", "Emilia."])
        self.assertEqual(post.call_count, 3)
        for call in post.call_args_list:
            self.assertEqual(call.args[0], "/api/chat")
            self.assertEqual(call.args[1]["keep_alive"], "1m")
            self.assertEqual(call.args[1]["model"], MODEL)

    async def test_failed_priming_never_fails_the_page(self) -> None:
        instance = translator()
        instance._instruction_header = "<start_of_turn>user\n"

        def fake_post(path, _payload):
            if path == "/api/generate":
                raise RuntimeError("Could not reach Ollama")
            return response("[0] The forest.")

        with patch.object(instance, "_post_json", side_effect=fake_post):
            output = await instance.translate([FOREST])

        self.assertEqual(output.texts, ["The forest."])
        self.assertIsNone(output.timings.prime_ms)

    def test_only_gemma_chat_templates_are_primed(self) -> None:
        gemma = '{{- if eq .Role "user" }}<start_of_turn>user\n{{ .Content }}<end_of_turn>'
        for template, expected in ((gemma, "<start_of_turn>user\n"), ("{{ .Prompt }}", None)):
            with self.subTest(template=template):
                instance = OllamaTranslator(model=MODEL)
                with patch.object(
                    instance,
                    "_get_json",
                    return_value={"models": [{"name": MODEL, "digest": "sha256:x"}]},
                ), patch.object(
                    instance, "_post_json", return_value={"template": template}
                ):
                    instance._refresh_model_info()

                self.assertEqual(instance._instruction_header, expected)

    async def test_glossary_is_prompted_and_missing_required_name_is_repaired(self) -> None:
        subaru = "\u30b9\u30d0\u30eb"
        source = f"{subaru}\u3092\u63a2\u3055\u306a\u3044\u3068"
        glossary = TranslationGlossary([GlossaryEntry(subaru, "Subaru")])
        instance = OllamaTranslator(model=MODEL, glossary=glossary)
        instance._digest = "sha256:test"
        with patch.object(
            instance,
            "_request",
            side_effect=[
                response("[0] I need to find Sven."),
                response("[0] I need to find Subaru."),
            ],
        ) as request:
            output = await instance.translate([source])

        self.assertEqual(output.texts, ["I need to find Subaru."])
        self.assertEqual(output.timings.repair_count, 1)
        repair_payload = instance._quality_payload([(0, source)], repair=True)
        repair_prompt = repair_payload["messages"][0]["content"]
        self.assertIn(f"{subaru} => Subaru", repair_prompt)
        self.assertIn(f"[0] {source}", repair_prompt)
        self.assertEqual(request.call_count, 2)

    async def test_timings_and_token_throughput_are_exposed(self) -> None:
        instance = translator()
        timed = response(
            "[0] Emilia.",
            total_duration=2_000_000_000,
            load_duration=100_000_000,
            prompt_eval_duration=300_000_000,
            eval_duration=500_000_000,
            prompt_eval_count=12,
            eval_count=10,
        )
        with patch.object(instance, "_request", return_value=timed):
            output = await instance.translate([EMILIA])

        self.assertEqual(output.timings.ollama_total_ms, 2000)
        self.assertEqual(output.timings.model_load_ms, 100)
        self.assertEqual(output.timings.prompt_tokens, 12)
        self.assertEqual(output.timings.output_tokens, 10)
        self.assertEqual(output.timings.tokens_per_second, 20)

    def test_non_loopback_url_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            OllamaTranslator(base_url="https://example.com")


if __name__ == "__main__":
    unittest.main()
