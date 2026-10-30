import asyncio
import json
import tempfile
import unittest
from io import BytesIO
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from PIL import Image

import pixiv_translate.app as app_module
from pixiv_translate.cache import ResultCache
from pixiv_translate.image_identity import artwork_identity
from pixiv_translate.jobs import JobStore
from pixiv_translate.models import PerformanceDiagnostics, TranslationResult
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.runner import TranslationRunner
from pixiv_translate.translators import OllamaTranslator


PREVIEW = "https://i.pximg.net/img-master/img/2026/07/22/21/51/02/147511080_p0_master1200.jpg"
ORIGINAL = "https://i.pximg.net/img-original/img/2026/07/22/21/51/02/147511080_p0.png"
VARIANT = "translategemma:12b-it-q4_K_M@installed-digest|glossary:test"


def save(cache, source=PREVIEW, *, content=b"preview", variant=VARIANT, edited=0, rendered=True):
    result = TranslationResult(
        image_width=822, image_height=1200, source_url=source, regions=[],
        translation_model="translategemma:12b-it-q4_K_M", edit_revision=edited,
        rendered_image_available=rendered,
        diagnostics=PerformanceDiagnostics(
            image_download_ms=8000, ocr_total_ms=2000, translation_total_ms=20000,
            manga_ocr_total_ms=1500, ollama_model_load_ms=5000, raster_total_ms=800,
            translation_model_digest="installed-digest",
        ),
    )
    if rendered:
        stream = BytesIO()
        Image.new("RGB", (822, 1200), "white").save(stream, "PNG")
        result._rendered_image_bytes = stream.getvalue()
    content_hash = cache.hash_content(content)
    assert cache.put(content_hash, source, result, variant)
    return content_hash, result


class SourceCacheTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache = ResultCache(self.temporary.name, "current-pipeline")

    def test_preview_and_original_share_revision_and_page_identity(self):
        self.assertEqual(artwork_identity(PREVIEW).key, artwork_identity(ORIGINAL).key)
        self.assertEqual(artwork_identity(PREVIEW + "?token=changed").key, artwork_identity(ORIGINAL).key)
        for value in (None, {}, [], "", "https://evil.test" + ORIGINAL[19:],
                      ORIGINAL.replace("https:", "http:"), ORIGINAL.replace("i.pximg.net", "user@i.pximg.net"),
                      ORIGINAL.replace("i.pximg.net", "i.pximg.net:443"),
                      PREVIEW.replace("_master1200", "_square1200"),
                      ORIGINAL.replace("img-original", "user-profile")):
            with self.subTest(value=value):
                self.assertIsNone(artwork_identity(value))

    def test_restart_reuses_preview_for_original_without_original_bytes(self):
        content_hash, result = save(self.cache)
        reloaded = ResultCache(self.temporary.name, "current-pipeline")
        entry = reloaded.get_by_source(ORIGINAL, VARIANT, 832, 1216)
        self.assertEqual(entry.content_hash, content_hash)
        self.assertEqual(entry.source_url, PREVIEW, "Edits must fetch the exact cached source")
        self.assertEqual(entry.result._rendered_image_bytes, result._rendered_image_bytes)
        self.assertEqual(reloaded._by_content, {}, "Lookup should not retain another copy of each PNG")

    def test_original_can_be_reused_for_preview(self):
        save(self.cache, ORIGINAL, content=b"original")
        self.assertIsNotNone(self.cache.get_by_source(PREVIEW, VARIANT, 822, 1200))

    def test_wrong_page_revision_work_namespace_variant_and_geometry_miss(self):
        save(self.cache)
        for url in (ORIGINAL.replace("_p0", "_p1"), ORIGINAL.replace("147511080", "147511081"),
                    ORIGINAL.replace("21/51/02", "21/51/03")):
            self.assertIsNone(self.cache.get_by_source(url, VARIANT))
        self.assertIsNone(self.cache.get_by_source(ORIGINAL, VARIANT + "different-digest"))
        self.assertIsNone(self.cache.get_by_source(ORIGINAL, VARIANT, 600, 600))
        self.assertIsNone(ResultCache(self.temporary.name, "other-pipeline").get_by_source(ORIGINAL, VARIANT))

    def test_transforms_do_not_alias_full_pages_even_at_same_aspect_ratio(self):
        transformed = PREVIEW.replace("/img-master/", "/c/600x600_80_a2/img-master/")
        save(self.cache)
        self.assertIsNone(self.cache.get_by_source(transformed, VARIANT, 822, 1200))
        save(self.cache, transformed, content=b"crop")
        entry = self.cache.get_by_source(transformed, VARIANT, 822, 1200)
        self.assertEqual(entry.source_url, transformed)
        self.assertEqual(self.cache.get_by_source(ORIGINAL, VARIANT).source_url, PREVIEW)

    def test_latest_manual_correction_wins_over_unedited_resolution_variant(self):
        save(self.cache, PREVIEW, edited=1)
        save(self.cache, ORIGINAL, content=b"original")
        self.assertEqual(self.cache.get_by_source(ORIGINAL, VARIANT).result.edit_revision, 1)
        save(self.cache, ORIGINAL, content=b"original", edited=2)
        self.assertEqual(self.cache.get_by_source(PREVIEW, VARIANT).result.edit_revision, 2)

    def test_put_and_prune_invalidate_source_index(self):
        self.assertIsNone(self.cache.get_by_source(PREVIEW, VARIANT))
        save(self.cache)
        self.assertIsNotNone(self.cache.get_by_source(PREVIEW, VARIANT))
        self.cache.max_bytes = 0
        self.cache.prune()
        self.assertIsNone(self.cache.get_by_source(PREVIEW, VARIANT))

    def test_deleted_truncated_and_invalid_png_are_misses(self):
        for mode in ("missing", "truncated", "invalid"):
            with self.subTest(mode=mode):
                content_hash, result = save(self.cache)
                self.assertIsNotNone(self.cache.get_by_source(PREVIEW, VARIANT))
                png = self.cache._artifact_path(content_hash, VARIANT)
                if mode == "missing":
                    png.unlink()
                elif mode == "truncated":
                    png.write_bytes(b"\x89PNG")
                else:
                    png.write_bytes(b"x" * len(result._rendered_image_bytes))
                self.assertIsNone(self.cache.get_by_source(PREVIEW, VARIANT))

    def test_malformed_source_record_is_ignored(self):
        content_hash, _ = save(self.cache)
        path = self.cache._cache_path(content_hash, VARIANT)
        for value in ([], {"source_url": {}}, {"source_url": PREVIEW, "result": []}):
            path.write_text(json.dumps(value), encoding="utf-8")
            self.assertIsNone(ResultCache(self.temporary.name, "current-pipeline").get_by_source(PREVIEW, VARIANT))

    def test_dom_only_entry_requires_explicit_dom_mode(self):
        save(self.cache, rendered=False)
        self.assertIsNone(self.cache.get_by_source(PREVIEW, VARIANT))
        self.assertIsNotNone(self.cache.get_by_source(PREVIEW, VARIANT, require_rendered=False))


class SourceLookupRunnerTest(unittest.IsolatedAsyncioTestCase):
    async def test_lookup_after_restart_queries_metadata_but_never_loads_ollama(self):
        with tempfile.TemporaryDirectory() as directory:
            translator = OllamaTranslator()
            self.assertEqual(translator.keep_alive, "1m")
            self.assertFalse(translator.prewarm_enabled)
            pipeline = TranslationPipeline(translator=translator)
            pipeline.renderer = object()
            with patch.object(translator, "_get_json", return_value={
                "models": [{"name": translator.model, "digest": "installed-digest"}]
            }) as get, patch.object(translator, "_post_json", return_value={"template": "{{ .Prompt }}"}) as post:
                variant = await pipeline.cache_identity()
                save(ResultCache(directory), variant=variant)
                translator._digest = None  # Restart with an unloaded model.
                get.reset_mock()
                post.reset_mock()
                runner = TranslationRunner(pipeline, ResultCache(directory))
                runner._busy = True  # Cache hits also bypass the expensive-job queue.
                with patch.object(pipeline, "process", side_effect=AssertionError("No inference")):
                    outcome = await asyncio.wait_for(runner.lookup_source(ORIGINAL, 832, 1216), 1)
                get.assert_called_once_with("/api/tags")
                post.assert_called_once_with("/api/show", {"model": translator.model})
            self.assertTrue(outcome.cache_hit)
            self.assertEqual(outcome.result.source_url, PREVIEW)
            diagnostics = outcome.result.diagnostics
            for field in ("image_download_ms", "ocr_total_ms", "manga_ocr_total_ms", "translation_total_ms",
                          "ollama_model_load_ms", "raster_total_ms"):
                self.assertEqual(getattr(diagnostics, field), 0, field)
            self.assertEqual(diagnostics.translation_model_digest, "installed-digest")

    async def test_unknown_source_does_not_even_query_model_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = TranslationPipeline()
            with patch.object(pipeline, "cache_identity", side_effect=AssertionError("No model queries")):
                self.assertIsNone(await TranslationRunner(pipeline, ResultCache(directory)).lookup_source("https://example.com/image.png"))


class SourceLookupApiTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache = ResultCache(self.temporary.name)
        pipeline = TranslationPipeline()
        pipeline.renderer = object()
        pipeline.cache_identity = AsyncMock(return_value=VARIANT)
        pipeline.process = AsyncMock(side_effect=AssertionError("No image download or inference"))
        self.runner = TranslationRunner(pipeline, self.cache)
        self.store = JobStore()
        self.patches = patch.multiple(app_module, runner=self.runner, store=self.store,
                                      _schedule_log=lambda *_: None, _write_diagnostics=lambda *_: None)
        self.patches.start()
        self.addCleanup(self.patches.stop)
        self.client = TestClient(app_module.app)
        self.addCleanup(self.client.close)

    def lookup(self, **extra):
        return self.client.post("/v1/jobs/cache", json={"source_url": ORIGINAL, **extra})

    def test_hit_is_immediately_completed_and_png_and_edit_source_are_preserved(self):
        content_hash, result = save(self.cache)
        # A fresh process reconstructs the index from existing schema-3 files.
        self.runner.result_cache = ResultCache(self.temporary.name)
        response = self.lookup(image_width=832, image_height=1216)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["protocol_version"], 3)
        self.assertTrue(payload["cache_hit"])
        job = payload["job"]
        snapshot = self.client.get(job["status_url"]).json()
        self.assertEqual(snapshot["stage"], "completed")
        self.assertEqual(snapshot["progress"], 1)
        self.assertEqual(snapshot["result"]["source_url"], PREVIEW)
        self.assertEqual(self.store.get(job["id"]).content_hash, content_hash)
        self.assertEqual(self.client.get(job["rendered_url"]).content, result._rendered_image_bytes)
        self.runner.pipeline.process.assert_not_called()

    def test_miss_does_not_create_a_job(self):
        before = self.store.retained()
        self.assertEqual(self.lookup().json(), {"protocol_version": 3, "cache_hit": False, "job": None})
        self.assertEqual(self.store.retained(), before)
        self.runner.pipeline.process.assert_not_called()

    def test_lookup_failure_falls_back_without_leaving_a_job(self):
        for error in (OSError("locked"), RuntimeError("model metadata unavailable"), TimeoutError()):
            with patch.object(self.runner, "lookup_source", side_effect=error):
                self.assertFalse(self.lookup().json()["cache_hit"])
        self.assertEqual(self.store.retained()["jobs"], 0)

    def test_lookup_has_a_two_second_deadline(self):
        original_wait_for = asyncio.wait_for

        async def bounded(awaitable, *, timeout):
            self.assertEqual(timeout, 2.0)
            return await original_wait_for(awaitable, timeout=0.01)

        async def hung(*_args):
            await asyncio.sleep(10)

        with patch.object(self.runner, "lookup_source", side_effect=hung), patch.object(app_module.asyncio, "wait_for", bounded):
            self.assertFalse(self.lookup().json()["cache_hit"])

    def test_dimensions_must_be_positive_and_paired_and_remote_origins_rejected(self):
        for dimensions in ({"image_width": 800}, {"image_width": 0, "image_height": 800},
                           {"image_width": 800, "image_height": 100001}):
            self.assertEqual(self.lookup(**dimensions).status_code, 422)
        response = self.client.post("/v1/jobs/cache", json={"source_url": ORIGINAL}, headers={"Origin": "https://evil.test"})
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
