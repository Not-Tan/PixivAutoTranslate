import asyncio
import tempfile
import unittest

from pixiv_translate.cache import ResultCache
from pixiv_translate.models import PerformanceDiagnostics, TranslationResult
from pixiv_translate.runner import JobAbandoned, TranslationRunner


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

    async def cache_identity(self):
        return "translategemma:12b-it-q4_K_M@fake-digest"

    async def process(
        self,
        _image_bytes,
        source_url,
        _on_progress,
        image_download_ms=None,
    ):
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0.02)
        self.active -= 1
        result = result_for(source_url)
        result.translation_model = "translategemma:12b-it-q4_K_M"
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


class GatedPipeline(FakePipeline):
    """Holds the b"slow" page until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def process(self, image_bytes, *args, **kwargs):
        if image_bytes == b"slow":
            await self.release.wait()
        return await super().process(image_bytes, *args, **kwargs)


async def ignore_progress(*_args):
    return None


async def eventually(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("Condition was not reached in time.")
        await asyncio.sleep(0.005)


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

    async def test_single_model_identity_reuses_one_cache_variant(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = FakePipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "single-model"))

            first = await runner.process(b"image", None, ignore_progress)
            cached = await runner.process(b"image", None, ignore_progress)

            self.assertFalse(first.cache_hit)
            self.assertTrue(cached.cache_hit)
            self.assertEqual(pipeline.calls, 1)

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

    async def test_cached_page_does_not_wait_behind_running_work(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = GatedPipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))
            await runner.process(b"cached", None, ignore_progress)
            slow = asyncio.create_task(
                runner.process(b"slow", None, ignore_progress, ticket="slow")
            )
            await eventually(lambda: runner.is_processing("slow"))

            cached = await asyncio.wait_for(
                runner.process(b"cached", None, ignore_progress), 1
            )

            self.assertTrue(cached.cache_hit)
            self.assertFalse(slow.done())
            pipeline.release.set()
            await slow

    async def test_queue_wait_does_not_count_toward_the_watchdog(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = FakePipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))

            # Each page takes about 0.02 s, so the last of ten waits ~0.18 s in
            # the queue: longer than its budget, which covers only its own work.
            outcomes = await asyncio.gather(
                *(
                    runner.process(
                        f"page-{page}".encode(),
                        None,
                        ignore_progress,
                        timeout_seconds=0.15,
                    )
                    for page in range(10)
                )
            )

            self.assertEqual(len(outcomes), 10)
            self.assertEqual(pipeline.calls, 10)

    async def test_watchdog_stops_a_hung_job_and_frees_the_queue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = GatedPipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))

            hung = asyncio.create_task(
                runner.process(
                    b"slow", None, ignore_progress, ticket="hung", timeout_seconds=0.2
                )
            )
            await eventually(lambda: runner.is_processing("hung"))
            following = asyncio.create_task(
                runner.process(b"next", None, ignore_progress, timeout_seconds=0.5)
            )

            with self.assertRaises(TimeoutError):
                await hung
            outcome = await asyncio.wait_for(following, 1)

            self.assertFalse(outcome.cache_hit)
            self.assertEqual(pipeline.calls, 1)

    async def test_job_nobody_waits_for_is_skipped_when_its_turn_comes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = FakePipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))

            with self.assertRaises(JobAbandoned):
                await runner.process(
                    b"image", None, ignore_progress, still_wanted=lambda: False
                )
            outcome = await asyncio.wait_for(
                runner.process(b"image", None, ignore_progress), 1
            )

            self.assertFalse(outcome.cache_hit)
            self.assertEqual(pipeline.calls, 1)

    async def test_queue_position_counts_the_running_job_and_earlier_waiters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pipeline = GatedPipeline()
            runner = TranslationRunner(pipeline, ResultCache(directory, "test"))
            running = asyncio.create_task(
                runner.process(b"slow", None, ignore_progress, ticket="first")
            )
            await eventually(lambda: runner.is_processing("first"))
            second = asyncio.create_task(
                runner.process(b"two", None, ignore_progress, ticket="second")
            )
            await eventually(lambda: runner.jobs_ahead("second") is not None)
            third = asyncio.create_task(
                runner.process(b"three", None, ignore_progress, ticket="third")
            )
            await eventually(lambda: runner.jobs_ahead("third") is not None)

            self.assertIsNone(runner.jobs_ahead("first"))
            self.assertEqual(runner.jobs_ahead("second"), 1)
            self.assertEqual(runner.jobs_ahead("third"), 2)
            pipeline.release.set()
            await asyncio.gather(running, second, third)


if __name__ == "__main__":
    unittest.main()
