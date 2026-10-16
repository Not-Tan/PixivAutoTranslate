import asyncio
import json
from io import BytesIO
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

import pixiv_translate.app as app_module
from pixiv_translate.cache import ResultCache
from pixiv_translate.jobs import JobStore
from pixiv_translate.models import JobStage, PerformanceDiagnostics, TranslationResult
from pixiv_translate.protocol import CACHE_PIPELINE_REVISION
from pixiv_translate.runner import RunOutcome, TranslationRunner
from pixiv_translate.gemini import GeminiTranslator
from pixiv_translate.pipeline import TranslationPipeline
from pixiv_translate.rendering import RasterRenderer


PNG_BYTES = b"\x89PNG\r\n\x1a\ndeterministic-render"


def completed_result(source_url: str | None) -> TranslationResult:
    result = TranslationResult(
        image_width=100,
        image_height=200,
        source_url=source_url,
        regions=[],
        rendered_image_available=True,
        diagnostics=PerformanceDiagnostics(),
    )
    result._rendered_image_bytes = PNG_BYTES
    return result


class FakeRenderedPipeline:
    renderer = object()

    def __init__(self) -> None:
        self.calls = 0

    async def cache_identity(self):
        return "translategemma:12b-it-q4_K_M@fake-digest"

    async def prewarm(self) -> dict[str, str]:
        return {"ocr": "ready", "manga_ocr": "disabled", "translator": "ready"}

    async def process(
        self,
        _image_bytes,
        source_url,
        on_progress,
        image_download_ms=None,
    ) -> TranslationResult:
        self.calls += 1
        await on_progress(
            JobStage.DETECTING,
            "Detecting text",
            0.25,
            {"cache_hit": False},
        )
        result = completed_result(source_url)
        result.translation_model = "translategemma:12b-it-q4_K_M"
        result.diagnostics.image_download_ms = image_download_ms
        return result


class BlockingPipeline:
    """Holds every uncached page until the test releases it."""

    renderer = None

    def __init__(self) -> None:
        self.release = threading.Event()
        self.started: list[bytes] = []

    async def cache_identity(self):
        return "translategemma:12b-it-q4_K_M@blocking"

    async def process(self, image_bytes, source_url, on_progress, image_download_ms=None):
        self.started.append(image_bytes)
        await on_progress(JobStage.DETECTING, "Detecting text", 0.25, None)
        await asyncio.to_thread(self.release.wait, 5)
        return completed_result(source_url)


class AppApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.originals = (
            app_module.store,
            app_module.pipeline,
            app_module.runner,
        )
        self.pipeline = FakeRenderedPipeline()
        self._install_runtime(self.pipeline)
        self.client = TestClient(app_module.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        app_module.store, app_module.pipeline, app_module.runner = self.originals
        self.temporary.cleanup()

    def _install_runtime(self, pipeline: FakeRenderedPipeline) -> None:
        app_module.store = JobStore()
        app_module.pipeline = pipeline
        app_module.runner = TranslationRunner(
            pipeline,
            ResultCache(self.temporary.name, namespace="api-protocol-v3"),
        )

    def _submit_and_poll(self, payload: bytes = b"image bytes") -> tuple[dict, dict]:
        accepted_response = self.client.post(
            "/v1/jobs?source_url=https%3A%2F%2Fi.pximg.net%2Fpage.png",
            content=payload,
            headers={"Content-Type": "image/png"},
        )
        self.assertEqual(accepted_response.status_code, 202)
        accepted = accepted_response.json()
        self.assertEqual(accepted["protocol_version"], 3)

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            response = self.client.get(accepted["status_url"])
            self.assertEqual(response.status_code, 200)
            snapshot = response.json()
            if snapshot["stage"] in {"completed", "failed"}:
                return accepted, snapshot
            time.sleep(0.01)
        self.fail("Job did not reach a terminal snapshot.")

    def _submit(self, payload: bytes) -> dict:
        response = self.client.post(
            "/v1/jobs", content=payload, headers={"Content-Type": "image/png"}
        )
        self.assertEqual(response.status_code, 202)
        return response.json()

    def _poll_until(self, accepted: dict, condition) -> dict:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            snapshot = self.client.get(accepted["status_url"]).json()
            if condition(snapshot):
                return snapshot
            time.sleep(0.01)
        self.fail(f"Job never reached the expected state; last: {snapshot}")

    def test_cache_namespace_includes_capture_pipeline_revision(self) -> None:
        namespace = json.loads(app_module.cache_namespace)

        self.assertEqual(
            namespace["pipeline_revision"],
            CACHE_PIPELINE_REVISION,
        )

    def test_health_reports_single_translation_and_recognition_models(self) -> None:
        payload = self.client.get("/health").json()

        self.assertEqual(payload["protocol_version"], 3)
        self.assertIn("ocr_recognition_model", payload)
        self.assertIn("translation_model", payload)
        self.assertGreater(payload["glossary_terms"], 0)
        self.assertIn("glossary_digest", payload)
        self.assertNotIn("translation_modes", payload)

    def test_health_reports_ollama_idle_memory_policy(self) -> None:
        configured = replace(app_module.settings, translator_provider="ollama", ollama_keep_alive="1m", ollama_prewarm_enabled=False)
        with patch.object(app_module, "settings", configured):
            payload = self.client.get("/health").json()
        self.assertEqual(payload["ollama_keep_alive"], "1m")
        self.assertFalse(payload["ollama_prewarm_enabled"])
        self.assertEqual(payload["translation_model"], configured.ollama_model)

    def test_gemini_health_does_not_expose_api_key(self) -> None:
        configured = replace(app_module.settings, translator_provider="gemini", gemini_api_key="private-test-key")
        with patch.object(app_module, "settings", configured):
            response = self.client.get("/health")
        self.assertEqual(response.json()["translation_model"], configured.gemini_model)
        self.assertEqual(response.json()["translation_location"], "cloud-text-only")
        self.assertTrue(response.json()["gemini_api_key_configured"])
        self.assertIsNone(response.json()["ollama_keep_alive"])
        self.assertIsNone(response.json()["ollama_prewarm_enabled"])
        self.assertNotIn("private-test-key", response.text)

    def test_gemini_job_and_png_cache_with_mocked_google_response(self) -> None:
        translator = GeminiTranslator("private-test-key", min_request_interval_seconds=0)
        self._install_runtime(TranslationPipeline(translator=translator, renderer=RasterRenderer()))
        stream = BytesIO()
        Image.new("RGB", (320, 480), "white").save(stream, format="PNG")
        response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": json.dumps({"translations": [{"id": 0, "text": "Demonstration text"}]})}
        ]}}]}
        with patch.object(translator, "_request", return_value=response) as request:
            accepted, snapshot = self._submit_and_poll(stream.getvalue())
            self.assertEqual(snapshot["stage"], "completed")
            self.assertEqual(snapshot["result"]["translation_model"], "gemini-3.8-flash")
            self.assertEqual(snapshot["result"]["regions"][0]["translated_text"], "Demonstration text")
            png = self.client.get(accepted["rendered_url"])
            self.assertEqual(png.status_code, 200)
            self.assertTrue(png.content.startswith(b"\x89PNG"))
            _, cached = self._submit_and_poll(stream.getvalue())
            self.assertEqual(cached["stage"], "completed")
            self.assertTrue(cached["result"]["diagnostics"]["cache_hit"])
            self.assertEqual(request.await_count, 1)

    def test_submit_poll_and_fetch_png_then_repeat_as_cache_hit(self) -> None:
        accepted, snapshot = self._submit_and_poll()

        self.assertEqual(snapshot["stage"], "completed")
        self.assertEqual(snapshot["protocol_version"], 3)
        self.assertEqual(snapshot["message"], "Rendered translation is ready")
        self.assertEqual(snapshot["progress"], 1)
        self.assertGreaterEqual(snapshot["revision"], 2)
        self.assertIsNotNone(snapshot["updated_at"])
        rendered = self.client.get(accepted["rendered_url"])
        self.assertEqual(rendered.status_code, 200)
        self.assertEqual(rendered.content, PNG_BYTES)

        cached_accepted, cached_snapshot = self._submit_and_poll()
        self.assertEqual(cached_snapshot["stage"], "completed")
        self.assertTrue(cached_snapshot["result"]["diagnostics"]["cache_hit"])
        self.assertEqual(self.pipeline.calls, 1)
        cached_png = self.client.get(cached_accepted["rendered_url"])
        self.assertEqual(cached_png.content, PNG_BYTES)

    def test_new_runtime_restores_disk_cache_without_pipeline_work(self) -> None:
        self._submit_and_poll(b"persisted image")
        self.client.__exit__(None, None, None)

        restarted_pipeline = FakeRenderedPipeline()
        self._install_runtime(restarted_pipeline)
        self.client = TestClient(app_module.app)
        self.client.__enter__()
        accepted, snapshot = self._submit_and_poll(b"persisted image")

        self.assertEqual(snapshot["stage"], "completed")
        self.assertTrue(snapshot["result"]["diagnostics"]["cache_hit"])
        self.assertEqual(restarted_pipeline.calls, 0)
        self.assertEqual(self.client.get(accepted["rendered_url"]).content, PNG_BYTES)

    def test_six_page_submission_reaches_a_terminal_png_for_every_job(self) -> None:
        accepted_jobs = []
        for page in range(6):
            response = self.client.post(
                f"/v1/jobs?source_url=https%3A%2F%2Fi.pximg.net%2Fpage-{page}.png",
                content=f"page-{page}".encode(),
                headers={"Content-Type": "image/png"},
            )
            self.assertEqual(response.status_code, 202)
            accepted_jobs.append(response.json())

        pending = {job["id"]: job for job in accepted_jobs}
        completed = {}
        deadline = time.monotonic() + 3
        while pending and time.monotonic() < deadline:
            for job_id, accepted in list(pending.items()):
                snapshot = self.client.get(accepted["status_url"]).json()
                if snapshot["stage"] in {"completed", "failed"}:
                    completed[job_id] = snapshot
                    del pending[job_id]
            time.sleep(0.01)

        self.assertEqual(pending, {})
        self.assertTrue(all(item["stage"] == "completed" for item in completed.values()))
        for accepted in accepted_jobs:
            self.assertEqual(self.client.get(accepted["rendered_url"]).content, PNG_BYTES)

    def test_cancel_drops_a_queued_page_but_finishes_the_running_one(self) -> None:
        pipeline = BlockingPipeline()
        self.addCleanup(pipeline.release.set)
        app_module.pipeline = pipeline
        app_module.runner = TranslationRunner(
            pipeline, ResultCache(self.temporary.name, namespace="cancel")
        )

        running = self._submit(b"running page")
        self._poll_until(running, lambda snapshot: snapshot["stage"] == "detecting")
        queued = self._submit(b"queued page")
        waiting = self._poll_until(
            queued,
            lambda snapshot: snapshot["message"] == "Waiting for 1 earlier page(s)",
        )
        self.assertEqual(waiting["stage"], "queued")

        cancelled = self.client.post(queued["cancel_url"]).json()
        kept = self.client.post(running["cancel_url"]).json()

        self.assertTrue(cancelled["cancelled"])
        self.assertFalse(kept["cancelled"])
        snapshot = self.client.get(queued["status_url"]).json()
        self.assertEqual(snapshot["stage"], "failed")
        self.assertIn("Cancelled", snapshot["error"])
        pipeline.release.set()
        finished = self._poll_until(
            running, lambda snapshot: snapshot["stage"] in {"completed", "failed"}
        )
        self.assertEqual(finished["stage"], "completed")
        self.assertEqual(pipeline.started, [b"running page"])

    def test_prefetched_page_waits_behind_a_page_on_screen(self) -> None:
        pipeline = BlockingPipeline()
        self.addCleanup(pipeline.release.set)
        app_module.pipeline = pipeline
        app_module.runner = TranslationRunner(
            pipeline, ResultCache(self.temporary.name, namespace="priority")
        )

        running = self._submit(b"running page")
        self._poll_until(running, lambda snapshot: snapshot["stage"] == "detecting")
        response = self.client.post(
            "/v1/jobs?priority=prefetch",
            content=b"next page",
            headers={"Content-Type": "image/png"},
        )
        self.assertEqual(response.status_code, 202)
        prefetch = response.json()
        on_screen = self._submit(b"page on screen")

        self._poll_until(
            on_screen,
            lambda snapshot: snapshot["message"] == "Waiting for 1 earlier page(s)",
        )
        self._poll_until(
            prefetch,
            lambda snapshot: snapshot["message"] == "Waiting for 2 earlier page(s)",
        )
        pipeline.release.set()
        self._poll_until(prefetch, lambda snapshot: snapshot["stage"] == "completed")
        self.assertEqual(
            pipeline.started, [b"running page", b"page on screen", b"next page"]
        )

    def test_unknown_priority_is_rejected(self) -> None:
        response = self.client.post(
            "/v1/jobs?priority=urgent",
            content=b"image",
            headers={"Content-Type": "image/png"},
        )

        self.assertEqual(response.status_code, 422)

    def test_legacy_quality_request_uses_the_single_model(self) -> None:
        response = self.client.post(
            "/v1/jobs?translation_mode=quality",
            content=b"quality image",
            headers={"Content-Type": "image/png"},
        )
        accepted = response.json()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            snapshot = self.client.get(accepted["status_url"]).json()
            if snapshot["stage"] == "completed":
                break
            time.sleep(0.01)
        self.assertNotIn("translation_mode", snapshot["result"])
        self.assertEqual(
            snapshot["result"]["translation_model"], "translategemma:12b-it-q4_K_M"
        )

    def test_legacy_fast_request_has_actionable_reload_error(self) -> None:
        response = self.client.post(
            "/v1/jobs?translation_mode=fast",
            content=b"stale extension image",
            headers={"Content-Type": "image/png"},
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("removed", response.json()["detail"])
        self.assertIn("0.4.1", response.json()["detail"])


class StartupCachePruneTest(unittest.TestCase):
    def test_startup_removes_results_from_other_pipeline_revisions(self) -> None:
        def namespace(revision: str, ocr_provider: str) -> str:
            return json.dumps(
                {"pipeline_revision": revision, "ocr_provider": ocr_provider},
                sort_keys=True,
            )

        current = namespace(CACHE_PIPELINE_REVISION, "paddleocr")
        other_settings = namespace(CACHE_PIPELINE_REVISION, "mock")
        with tempfile.TemporaryDirectory() as directory:
            for entry_namespace in (
                current,
                other_settings,
                namespace("retired-revision", "paddleocr"),
            ):
                writer = ResultCache(directory, namespace=entry_namespace)
                writer.put(writer.hash_content(b"page"), None, completed_result(None))
            runner = TranslationRunner(
                FakeRenderedPipeline(), ResultCache(directory, namespace=current)
            )
            records = []
            with (
                patch.object(app_module, "runner", runner),
                patch.object(
                    app_module,
                    "_write_log",
                    lambda _level, record: records.append(record),
                ),
            ):
                app_module._prune_result_cache()

            remaining = {
                json.loads(path.read_text(encoding="utf-8"))["namespace"]
                for path in Path(directory).glob("*.json")
            }

        self.assertEqual(remaining, {current, other_settings})
        self.assertEqual(records[0]["event"], "cache_prune")
        self.assertEqual(records[0]["obsolete_entries"], 1)
        self.assertTrue(app_module._from_another_pipeline_revision("not json"))


class RenderedImageEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def test_returns_the_completed_png_artifact(self) -> None:
        job = app_module.store.create()
        job.rendered_image = PNG_BYTES

        response = await app_module.get_rendered_image(job.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.body, job.rendered_image)
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_pending_artifact_returns_conflict(self) -> None:
        job = app_module.store.create()

        with self.assertRaises(HTTPException) as raised:
            await app_module.get_rendered_image(job.id)

        self.assertEqual(raised.exception.status_code, 409)


class TerminalPublicationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.originals = (
            app_module.store,
            app_module.runner,
            app_module.settings,
        )
        app_module.store = JobStore()

    def tearDown(self) -> None:
        app_module.store, app_module.runner, app_module.settings = self.originals

    async def test_completion_is_published_before_blocking_diagnostics(self) -> None:
        release = threading.Event()
        started = threading.Event()

        class ImmediateRunner:
            async def process(self, *_args, **_kwargs):
                return RunOutcome(completed_result(None), False, "hash", PNG_BYTES)

        def blocking_diagnostics(*_args):
            started.set()
            release.wait(1)

        app_module.runner = ImmediateRunner()
        job = app_module.store.create()
        try:
            with patch.object(app_module, "_write_diagnostics", blocking_diagnostics):
                await app_module._run_job(job.id, b"image", None, None)
                snapshot = app_module.store.snapshot(job.id)
                self.assertEqual(snapshot.stage, JobStage.COMPLETED)
                self.assertEqual(snapshot.result.image_width, 100)
                self.assertEqual(app_module.store.get(job.id).rendered_image, PNG_BYTES)
                self.assertTrue(await asyncio.to_thread(started.wait, 0.25))
        finally:
            release.set()

    async def test_completion_survives_diagnostics_exception(self) -> None:
        class ImmediateRunner:
            async def process(self, *_args, **_kwargs):
                return RunOutcome(completed_result(None), False, "hash", PNG_BYTES)

        def broken_diagnostics(*_args):
            raise RuntimeError("logger broke")

        app_module.runner = ImmediateRunner()
        job = app_module.store.create()
        with patch.object(app_module, "_write_diagnostics", broken_diagnostics):
            await app_module._run_job(job.id, b"image", None, None)
            await asyncio.sleep(0.02)

        self.assertEqual(app_module.store.snapshot(job.id).stage, JobStage.COMPLETED)

    async def test_watchdog_publishes_failed_terminal_snapshot(self) -> None:
        class HungPipeline:
            async def cache_identity(self):
                return "hung"

            async def process(self, *_args, **_kwargs):
                await asyncio.sleep(1)

        app_module.settings = replace(
            app_module.settings,
            job_timeout_seconds=0.01,
        )
        with tempfile.TemporaryDirectory() as directory:
            app_module.runner = TranslationRunner(
                HungPipeline(), ResultCache(directory, namespace="watchdog")
            )
            job = app_module.store.create()

            await app_module._run_job(job.id, b"image", None, None)

        snapshot = app_module.store.snapshot(job.id)
        self.assertEqual(snapshot.stage, JobStage.FAILED)
        self.assertEqual(snapshot.progress, 1)
        self.assertIn("timed out", snapshot.error)

    async def test_queued_job_nobody_polls_is_skipped(self) -> None:
        pipeline = FakeRenderedPipeline()
        with tempfile.TemporaryDirectory() as directory:
            app_module.runner = TranslationRunner(
                pipeline, ResultCache(directory, namespace="abandoned")
            )
            job = app_module.store.create()
            job.last_seen -= app_module.ABANDONED_JOB_SECONDS + 1

            await app_module._run_job(job.id, b"image", None, None)

        snapshot = app_module.store.snapshot(job.id)
        self.assertEqual(snapshot.stage, JobStage.FAILED)
        self.assertIn("stopped waiting", snapshot.error)
        self.assertEqual(pipeline.calls, 0)


class JobSnapshotTest(unittest.TestCase):
    def test_each_transition_updates_authoritative_snapshot_fields(self) -> None:
        store = JobStore()
        job = store.create()
        first = store.snapshot(job.id)
        store.add_event(job.id, JobStage.DETECTING, "Detecting", 0.25)
        second = store.snapshot(job.id)

        self.assertEqual(first.revision, 1)
        self.assertEqual(second.revision, 2)
        self.assertEqual(second.message, "Detecting")
        self.assertEqual(second.progress, 0.25)
        self.assertGreaterEqual(second.updated_at, first.updated_at)
        self.assertEqual(second.protocol_version, 3)

    def test_log_sanitizer_never_retains_binary_payloads(self) -> None:
        sanitized = app_module._without_binary(
            {"job_id": "one", "payload": [b"image bytes"]}
        )
        self.assertEqual(sanitized["payload"], ["<binary omitted>"])

    def test_completed_sse_event_remains_json_serializable(self) -> None:
        store = JobStore()
        job = store.create()
        event = store.complete(job.id, completed_result(None), PNG_BYTES, "Ready")

        payload = event.model_dump(mode="json")["payload"]
        self.assertEqual(payload["result"]["image_width"], 100)


if __name__ == "__main__":
    unittest.main()
