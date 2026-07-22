import asyncio
import tempfile
import unittest

from pixiv_translate.cache import ResultCache
from pixiv_translate.models import PerformanceDiagnostics, TranslationResult
from pixiv_translate.runner import TranslationRunner


def result_for(source_url: str | None) -> TranslationResult:
    return TranslationResult(
        image_width=100,
        image_height=200,
        source_url=source_url,
        regions=[],
        diagnostics=PerformanceDiagnostics(),
    )


class FakePipeline:
    def __init__(self) -> None:
        self.calls = 0
        self.active = 0
        self.max_active = 0
        self.modes = []

    async def cache_identity(self, translation_mode):
        return f"{translation_mode}:fake@digest"

    async def process(
        self,
        _image_bytes,
        source_url,
        _on_progress,
        image_download_ms=None,
        translation_mode="fast",
    ):
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.modes.append(translation_mode)
        await asyncio.sleep(0.02)
        self.active -= 1
        result = result_for(source_url)
        result.translation_mode = translation_mode
        result.translation_model = f"fake-{translation_mode}"
        result.diagnostics.image_download_ms = image_download_ms
        return result


class FakeRenderedPipeline(FakePipeline):
    renderer = object()

    def __init__(self) -> None:
        super().__init__()
        self.render_calls = 0

    async def process(self, *args, **kwargs):
        result = await super().process(*args, **kwargs)
        result.rendered_image_available = True
        result._rendered_image_bytes = b"fresh-png"
        return result

    async def render_cached(self, _image_bytes, result):
        self.render_calls += 1
        result.rendered_image_available = True
        result._rendered_image_bytes = b"rebuilt-png"
        return result._rendered_image_bytes


async def ignore_progress(*_args):
    return None


class ResultCacheTest(unittest.TestCase):
    def test_disk_cache_reuses_content_for_a_different_url(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = ResultCache(directory, namespace="test")
            content_hash = cache.hash_content(b"same image")
            original = result_for("https://i.pximg.net/first.png")
            self.assertTrue(cache.put(content_hash, original.source_url, original))

            reloaded = ResultCache(directory, namespace="test")
            cached = reloaded.get(
                content_hash, "https://i.pximg.net/second.png"
            )

            self.assertIsNotNone(cached)
            self.assertEqual(cached.image_width, 100)

    def test_disk_cache_restores_the_rendered_png(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = ResultCache(directory, namespace="rendered-test")
            content_hash = cache.hash_content(b"rendered image")
            original = result_for("https://i.pximg.net/rendered.png")
            original.rendered_image_available = True
            original._rendered_image_bytes = b"\x89PNG\r\n\x1a\nrendered"

            self.assertTrue(cache.put(content_hash, original.source_url, original))

            reloaded = ResultCache(directory, namespace="rendered-test")
            cached = reloaded.get(content_hash, original.source_url)

            self.assertIsNotNone(cached)
            self.assertTrue(cached.rendered_image_available)
            self.assertEqual(
                cached._rendered_image_bytes,
                b"\x89PNG\r\n\x1a\nrendered",
            )

    def test_missing_rendered_png_invalidates_the_cache_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = ResultCache(directory, namespace="missing-artifact-test")
            content_hash = cache.hash_content(b"rendered image")
            original = result_for(None)
            original.rendered_image_available = True
            original._rendered_image_bytes = b"\x89PNG\r\n\x1a\nrendered"
            self.assertTrue(cache.put(content_hash, None, original))
            next(cache.directory.glob("*.png")).unlink()

            reloaded = ResultCache(directory, namespace="missing-artifact-test")

            self.assertIsNone(reloaded.get(content_hash, None))


class TranslationRunnerTest(unittest.IsolatedAsyncioTestCase):
    async def test_completed_result_is_reused_without_running_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = FakePipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))

            first = await runner.process(
                b"image", "https://i.pximg.net/one.png", ignore_progress, 10
            )
            second = await runner.process(
                b"image", "https://i.pximg.net/one.png", ignore_progress, 2
            )

            self.assertFalse(first.cache_hit)
            self.assertTrue(second.cache_hit)
            self.assertTrue(second.result.diagnostics.cache_hit)
            self.assertEqual(second.result.diagnostics.image_download_ms, 2)
            self.assertEqual(pipeline.calls, 1)

    async def test_only_one_unique_image_is_processed_at_a_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = FakePipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))

            await asyncio.gather(
                runner.process(b"first", None, ignore_progress),
                runner.process(b"second", None, ignore_progress),
            )

            self.assertEqual(pipeline.calls, 2)
            self.assertEqual(pipeline.max_active, 1)

    async def test_fast_and_quality_use_separate_cache_variants(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = FakePipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "modes"))

            fast = await runner.process(b"image", None, ignore_progress, translation_mode="fast")
            quality = await runner.process(
                b"image", None, ignore_progress, translation_mode="quality"
            )
            cached_fast = await runner.process(
                b"image", None, ignore_progress, translation_mode="fast"
            )

            self.assertFalse(fast.cache_hit)
            self.assertFalse(quality.cache_hit)
            self.assertTrue(cached_fast.cache_hit)
            self.assertEqual(pipeline.modes, ["fast", "quality"])

    async def test_disk_cached_translation_restores_the_raster(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first_pipeline = FakeRenderedPipeline()
            first_runner = TranslationRunner(
                first_pipeline,
                ResultCache(directory, "render-test"),
            )
            await first_runner.process(b"image", None, ignore_progress)

            cached_pipeline = FakeRenderedPipeline()
            cached_runner = TranslationRunner(
                cached_pipeline,
                ResultCache(directory, "render-test"),
            )
            outcome = await cached_runner.process(
                b"image", None, ignore_progress
            )

            self.assertTrue(outcome.cache_hit)
            self.assertEqual(cached_pipeline.calls, 0)
            self.assertEqual(cached_pipeline.render_calls, 0)
            self.assertEqual(outcome.rendered_image_bytes, b"fresh-png")


if __name__ == "__main__":
    unittest.main()
