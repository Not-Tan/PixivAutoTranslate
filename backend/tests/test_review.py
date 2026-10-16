import asyncio
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import pixiv_translate.app as app_module
from pixiv_translate.cache import ResultCache
from pixiv_translate.jobs import JobStore
from pixiv_translate.models import BoundingBox, RegionEdit, TextRegion
from pixiv_translate.ocr import OcrExtraction, OcrTimings, RecognizedRegion
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.rendering import RasterRenderer
from pixiv_translate.runner import TranslationRunner
from pixiv_translate.stage_cache import StageCache
from pixiv_translate.translators import TranslationOutput, TranslationTimings


def source_image():
    image = Image.new("RGB", (320, 480), "white")
    ImageDraw.Draw(image).rectangle((225, 45, 250, 200), fill="black")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def make_pipeline(directory, identity="model-a"):
    extractor = AsyncMock()
    extractor.recognition_model = "test-ocr"
    extractor.extract.return_value = OcrExtraction([
        RecognizedRegion(BoundingBox(x=.7, y=.08, width=.15, height=.4), "森は危険", .95),
        RecognizedRegion(BoundingBox(x=.1, y=.65, width=.2, height=.2), "エミリア", .91),
    ], OcrTimings())
    translator = AsyncMock()
    translator.cache_identity.return_value = identity
    translator.translate.return_value = TranslationOutput(
        ["The forest is dangerous.", ""], TranslationTimings(model="test-model"), {1: "Needs review"})
    return TranslationPipeline(
        extractor, translator, renderer=RasterRenderer(inpaint_worker=object()),
        stage_cache=StageCache(Path(directory) / "stages"),
    )


async def progress(*args):
    pass


class StageAndReviewTest(unittest.IsolatedAsyncioTestCase):
    async def test_partial_page_preserves_failed_pixels_and_order(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = make_pipeline(directory)
            original = source_image()
            result = await pipeline.process(original, None, progress)
            self.assertEqual([r.translation_status for r in result.regions], ["translated", "failed"])
            bounds = (32, 312, 96, 408)
            before = Image.open(BytesIO(original)).convert("RGB").crop(bounds)
            after = Image.open(BytesIO(result._rendered_image_bytes)).crop(bounds)
            self.assertEqual(before.tobytes(), after.tobytes())
            self.assertEqual(result.regions[1].cleanup_mode, "none")

    async def test_restart_render_reuses_both_stages_and_model_change_reuses_ocr(self):
        with tempfile.TemporaryDirectory() as directory:
            first = make_pipeline(directory)
            await first.process(source_image(), None, progress)
            restarted = make_pipeline(directory)
            result = await restarted.process(source_image(), None, progress)
            restarted.extractor.extract.assert_not_awaited()
            restarted.translator.translate.assert_not_awaited()
            self.assertTrue(result.diagnostics.translation_cache_hit)
            changed = make_pipeline(directory, "model-b")
            result = await changed.process(source_image(), None, progress)
            changed.extractor.extract.assert_not_awaited()
            changed.translator.translate.assert_awaited_once()
            self.assertTrue(result.diagnostics.ocr_cache_hit)

    async def test_manual_edit_skips_models_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = make_pipeline(directory)
            result = await pipeline.process(source_image(), None, progress)
            pipeline.translator.translate.reset_mock()
            corrected = await pipeline.revise(source_image(), result, RegionEdit(
                region_id="region-2", action="translation", text="Emilia"), progress)
            pipeline.translator.translate.assert_not_awaited()
            self.assertEqual(corrected.regions[0].translated_text, result.regions[0].translated_text)
            self.assertEqual(corrected.regions[1].translation_status, "edited")
            self.assertEqual(result.regions[1].translation_status, "failed")
            restarted = make_pipeline(directory)
            restored = await restarted.process(source_image(), None, progress)
            self.assertEqual(restored.regions[1].translated_text, "Emilia")
            self.assertEqual(restored.edit_revision, 1)

    async def test_ocr_edit_and_retry_translate_only_selected_region(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = make_pipeline(directory)
            result = await pipeline.process(source_image(), None, progress)
            pipeline.translator.translate.reset_mock()
            pipeline.translator.translate.return_value = TranslationOutput(["Emilia"], TranslationTimings())
            corrected = await pipeline.revise(source_image(), result, RegionEdit(
                region_id="region-2", action="source", text="エミリアです"), progress)
            pipeline.translator.translate.assert_awaited_once_with(["エミリアです"])
            self.assertEqual(corrected.regions[1].original_source_text, "エミリア")
            self.assertEqual(corrected.regions[0].translated_text, result.regions[0].translated_text)
            pipeline.translator.translate.side_effect = RuntimeError("Ollama unavailable")
            failed = await pipeline.revise(source_image(), corrected, RegionEdit(
                region_id="region-2", action="retry"), progress)
            self.assertEqual(failed.regions[0].translated_text, result.regions[0].translated_text)
            self.assertEqual(failed.regions[1].translation_status, "failed")
            self.assertIn("unavailable", failed.regions[1].translation_error)

    async def test_stale_edit_cannot_overwrite_newer_correction(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = make_pipeline(directory)
            runner = TranslationRunner(pipeline, ResultCache(Path(directory) / "results"))
            first = await runner.process(source_image(), None, progress)
            edit = RegionEdit(region_id="region-2", action="translation", text="Emilia")
            await runner.process(source_image(), None, progress, correction=(first.result, edit))
            with self.assertRaisesRegex(ValueError, "newer corrections"):
                await runner.process(source_image(), None, progress, correction=(first.result, edit))
            latest = await runner.process(source_image(), None, progress)
            self.assertEqual(latest.result.regions[1].translated_text, "Emilia")

    async def test_stage_cache_corruption_and_capacity(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = StageCache(directory, max_bytes=200)
            a, b = cache.key("a"), cache.key("b")
            cache.put("ocr", a, {"text": "a" * 110})
            cache.put("ocr", b, {"text": "b" * 110})
            self.assertIsNone(cache.get("ocr", a))
            self.assertIsNotNone(cache.get("ocr", b))
            cache.path("ocr", b).write_text("broken", encoding="utf-8")
            self.assertIsNone(cache.get("ocr", b))

    async def test_failed_region_is_restored_even_under_neighbor_cover(self):
        image = Image.new("RGB", (320, 480), "white")
        ImageDraw.Draw(image).rectangle((200, 80, 220, 180), fill="black")
        box = BoundingBox(x=.6, y=.1, width=.15, height=.4)
        successful = TextRegion(id="region-1", source_bbox=box, overlay_bbox=box,
            source_text="森", translated_text="Forest", confidence=.9)
        failed = successful.model_copy(update={"id": "region-2", "translated_text": "", "translation_status": "failed"})
        result = RasterRenderer(inpaint_worker=object()).render(image, [successful, failed])
        after = Image.open(BytesIO(result.image_bytes))
        self.assertEqual(after.crop((195, 70, 230, 185)).tobytes(), image.crop((195, 70, 230, 185)).tobytes())


class ReviewApiTest(unittest.TestCase):
    def test_submit_correct_poll_reload_and_reject_wrong_image(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = make_pipeline(directory)
            runner = TranslationRunner(pipeline, ResultCache(Path(directory) / "results"))
            with patch.object(app_module, "pipeline", pipeline), patch.object(app_module, "runner", runner), patch.object(app_module, "store", JobStore()):
                with TestClient(app_module.app) as client:
                    def poll(job):
                        for _ in range(300):
                            snapshot = client.get(job["status_url"]).json()
                            if snapshot["stage"] in {"completed", "failed"}:
                                self.assertEqual(snapshot["stage"], "completed", snapshot)
                                return snapshot["result"]
                            time.sleep(.01)
                        self.fail("job did not complete")
                    original = source_image()
                    job = client.post("/v1/jobs", content=original, headers={"Content-Type": "image/png"}).json()
                    result = poll(job)
                    self.assertEqual(result["regions"][1]["translation_status"], "failed")
                    endpoint = f"/v1/jobs/{job['id']}/regions/region-2"
                    invalid = client.post(endpoint, params={"action": "translation", "text": "Emilia"}, content=b"wrong image")
                    self.assertEqual(invalid.status_code, 409)
                    empty = client.post(endpoint, params={"action": "translation"}, content=original)
                    self.assertEqual(empty.status_code, 422)
                    edited = client.post(endpoint, params={"action": "translation", "text": "Emilia"}, content=original)
                    self.assertEqual(edited.status_code, 202, edited.text)
                    edited_job = edited.json()
                    result = poll(edited_job)
                    self.assertEqual(result["regions"][1]["translated_text"], "Emilia")
                    self.assertEqual(client.get(edited_job["rendered_url"]).status_code, 200)
                    reload_job = client.post("/v1/jobs", content=original, headers={"Content-Type": "image/png"}).json()
                    self.assertEqual(poll(reload_job)["regions"][1]["translated_text"], "Emilia")
                    self.assertEqual(pipeline.translator.translate.await_count, 1)


if __name__ == "__main__":
    unittest.main()
