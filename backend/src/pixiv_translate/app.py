from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Path as PathParameter, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from .cache import ResultCache
from .config import Settings
from .factory import build_pipeline
from .exports import ExportLibrary, ExportUnavailable
from .job_logging import configure_job_logger
from .jobs import TERMINAL_STAGES, JobStore
from .models import CacheLookupRequest, JobAccepted, JobSnapshot, JobStage, RegionEdit, TranslationResult
from .protocol import BACKEND_VERSION, CACHE_PIPELINE_REVISION, PROTOCOL_VERSION
from .runner import JobAbandoned, JobPriority, RunOutcome, TranslationRunner


# A queued job whose status nobody has requested for this long belongs to a
# closed tab. Chrome throttles polling in hidden tabs to about once a minute.
ABANDONED_JOB_SECONDS = 180.0

settings = Settings.from_env()
MAX_IMAGE_BYTES = settings.max_image_mb * 1024 * 1024
store = JobStore()
pipeline = build_pipeline(settings)
glossary = getattr(pipeline, "glossary", None)
diagnostics_logger = configure_job_logger(settings.log_dir)
active_tasks: set[asyncio.Task] = set()
job_tasks: dict[str, asyncio.Task] = {}
prewarm_status: dict[str, str] = {
    "ocr": "pending",
    "manga_ocr": "pending" if settings.manga_ocr_enabled else "disabled",
    "translator": "pending",
}

cache_namespace = json.dumps(
    {
        "pipeline_revision": CACHE_PIPELINE_REVISION,
        "ocr_provider": settings.ocr_provider,
        "ocr_recognition_model": settings.ocr_recognition_model,
        "ocr_detection_max_side": settings.ocr_detection_max_side,
        "manga_ocr_enabled": settings.manga_ocr_enabled,
        "manga_ocr_model": settings.manga_ocr_model,
        "manga_ocr_confidence_threshold": settings.manga_ocr_confidence_threshold,
        "manga_ocr_padding_ratio": settings.manga_ocr_padding_ratio,
        "manga_ocr_max_blocks_per_page": settings.manga_ocr_max_blocks_per_page,
        "glossary_digest": getattr(glossary, "digest", None),
        "raster_rendering_enabled": settings.raster_rendering_enabled,
        "typesetting_font_path": settings.typesetting_font_path,
        "inpaint_radius": settings.inpaint_radius,
        "translator_provider": settings.translator_provider,
        "target_language": settings.target_language,
        "ollama_model": settings.ollama_model,
        **({"gemini_model": settings.gemini_model} if settings.translator_provider == "gemini" else {}),
    },
    sort_keys=True,
)
result_cache = ResultCache(
    settings.result_cache_dir,
    namespace=cache_namespace,
    # 0 disables the size limit.
    max_bytes=settings.result_cache_max_mb * 1024 * 1024 or None,
)
runner = TranslationRunner(pipeline, result_cache)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await asyncio.to_thread(_prune_result_cache)
    prewarm_status.update(await pipeline.prewarm())
    _schedule_log({"event": "prewarm", "providers": prewarm_status})
    yield


app = FastAPI(
    title="Pixiv AutoTranslate Backend",
    version=BACKEND_VERSION,
    description="Local OCR/cleanup/typesetting with local or opt-in Gemini text translation.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.get("/health")
async def health() -> dict[str, object]:
    return {
        "status": "ok",
        "version": BACKEND_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "ocr_provider": settings.ocr_provider,
        "ocr_recognition_model": settings.ocr_recognition_model,
        "translator_provider": settings.translator_provider,
        "translation_model": settings.translation_model,
        "ollama_keep_alive": settings.ollama_keep_alive if settings.translator_provider == "ollama" else None,
        "ollama_prewarm_enabled": settings.ollama_prewarm_enabled if settings.translator_provider == "ollama" else None,
        "translation_location": "cloud-text-only" if settings.translator_provider == "gemini" else "local",
        "gemini_api_key_configured": bool(settings.gemini_api_key) if settings.translator_provider == "gemini" else None,
        "glossary_path": settings.glossary_path,
        "glossary_terms": len(getattr(glossary, "entries", ())),
        "glossary_digest": getattr(glossary, "digest", None),
        "raster_rendering_enabled": settings.raster_rendering_enabled,
        "prewarm": prewarm_status,
        "processing_limit": 1,
        "retained_jobs": store.retained(),
    }


def _check_export_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return  # Browser-managed downloads and direct local API clients.
    if re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
        return
    try:
        parsed = urlparse(origin)
        if parsed.scheme in {"http", "https"} and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
            return
    except ValueError:
        pass
    raise HTTPException(status_code=403, detail="Exports are available only to the extension or a local client.")


@app.get("/v1/exports/{work_id}")
def export_manifest(
    request: Request,
    work_id: str = PathParameter(pattern=r"^[1-9][0-9]{0,19}$"),
    expected_pages: int | None = Query(default=None, ge=1, le=10000),
) -> dict:
    _check_export_origin(request)
    return ExportLibrary(runner.result_cache).manifest(work_id, expected_pages)


@app.get("/v1/exports/{work_id}/download")
def download_export(
    request: Request,
    work_id: str = PathParameter(pattern=r"^[1-9][0-9]{0,19}$"),
    page_index: int | None = Query(default=None, ge=0, le=9999),
    expected_pages: int | None = Query(default=None, ge=1, le=10000),
):
    _check_export_origin(request)
    try:
        artifact, filename, media_type = ExportLibrary(runner.result_cache).prepare(work_id, page_index, expected_pages)
    except ExportUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=507, detail="Not enough temporary storage or permission to prepare the export.") from exc
    size = artifact.seek(0, 2)
    artifact.seek(0)

    def chunks():
        try:
            while block := artifact.read(1024 * 1024):
                yield block
        finally:
            artifact.close()

    return StreamingResponse(
        chunks(), media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Content-Length": str(size), "Cache-Control": "no-store"},
        background=BackgroundTask(artifact.close),
    )


@app.post("/v1/jobs", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def create_job(
    request: Request,
    source_url: str | None = Query(default=None, max_length=4096),
    download_ms: float | None = Query(default=None, ge=0, le=600_000),
    translation_mode: str | None = Query(default=None),
    # Pages translated ahead of the reader wait behind every page on screen.
    priority: Literal["visible", "prefetch"] = Query(default="visible"),
) -> JobAccepted:
    if translation_mode is not None and translation_mode.lower() != "quality":
        raise HTTPException(
            status_code=409,
            detail=(
                "Fast mode was removed in Pixiv AutoTranslate 0.4.1. Restart the "
                "backend, reload extension 0.7.1, and fully refresh every Pixiv tab."
            ),
        )
    content_type = request.headers.get("content-type", "")
    if not (content_type.startswith("image/") or content_type == "application/octet-stream"):
        raise HTTPException(status_code=415, detail="Request body must contain image bytes.")

    image_bytes = await request.body()
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Image body is empty.")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds the configured size limit.")

    job = store.create()
    job.content_hash = ResultCache.hash_content(image_bytes)
    _schedule_log(
        {
            "event": "stage_transition",
            "job_id": job.id,
            "revision": job.revision,
            "stage": job.stage.value,
            "progress": job.progress,
            "cache_status": "unknown",
            "priority": priority,
        }
    )
    task = asyncio.create_task(
        _run_job(
            job.id,
            image_bytes,
            source_url,
            download_ms,
            JobPriority[priority.upper()],
        )
    )
    _track_task(task)
    job_tasks[job.id] = task
    task.add_done_callback(lambda _done, job_id=job.id: job_tasks.pop(job_id, None))
    return JobAccepted(
        id=job.id,
        status_url=f"/v1/jobs/{job.id}",
        events_url=f"/v1/jobs/{job.id}/events",
        rendered_url=f"/v1/jobs/{job.id}/rendered",
        cancel_url=f"/v1/jobs/{job.id}/cancel",
    )


@app.post("/v1/jobs/cache")
async def lookup_cached_job(lookup: CacheLookupRequest, request: Request) -> dict:
    _check_export_origin(request)
    started = time.perf_counter()
    try:
        # A cache optimization must not hold up a normal submission indefinitely.
        outcome = await asyncio.wait_for(runner.lookup_source(
            lookup.source_url, lookup.image_width, lookup.image_height,
        ), timeout=2.0)
    except (TimeoutError, OSError, RuntimeError) as exc:
        _schedule_log({"event": "source_cache_lookup", "cache_status": "unavailable",
                       "exception": str(exc) or type(exc).__name__})
        return {"protocol_version": PROTOCOL_VERSION, "cache_hit": False, "job": None}
    if outcome is None:
        _schedule_log({"event": "source_cache_lookup", "cache_status": "miss",
                       "lookup_ms": (time.perf_counter() - started) * 1000})
        return {"protocol_version": PROTOCOL_VERSION, "cache_hit": False, "job": None}
    job = store.create()
    job.content_hash = outcome.content_hash
    terminal = store.complete(job.id, outcome.result, outcome.rendered_image_bytes,
                              "Cached translation ready; source download skipped")
    _schedule_log({"event": "terminal", "job_id": job.id, "revision": terminal.sequence,
                   "stage": terminal.stage.value, "cache_status": "hit", "outcome": "completed",
                   "source_download_skipped": True,
                   "rendered_image_available": outcome.result.rendered_image_available})
    _track_task(asyncio.create_task(asyncio.to_thread(_write_diagnostics, job.id, outcome)))
    accepted = JobAccepted(id=job.id, status_url=f"/v1/jobs/{job.id}",
                           events_url=f"/v1/jobs/{job.id}/events", rendered_url=f"/v1/jobs/{job.id}/rendered",
                           cancel_url=f"/v1/jobs/{job.id}/cancel")
    return {"protocol_version": PROTOCOL_VERSION, "cache_hit": True, "job": accepted.model_dump(mode="json")}


@app.get("/v1/jobs/{job_id}", response_model=JobSnapshot)
async def get_job(job_id: str) -> JobSnapshot:
    if store.get(job_id) is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    store.touch(job_id)
    _publish_queue_position(job_id)
    return store.snapshot(job_id)


@app.post("/v1/jobs/{job_id}/regions/{region_id}", response_model=JobAccepted, status_code=202)
async def correct_region(
    job_id: str, region_id: str, request: Request,
    action: Literal["retry", "source", "translation"] = Query(),
    text: str = Query(default="", max_length=8000),
) -> JobAccepted:
    previous = store.get(job_id)
    if previous is None or previous.result is None:
        raise HTTPException(409, "This review session expired. Translate the image again to reopen its cached result.")
    if not any(region.id == region_id for region in previous.result.regions):
        raise HTTPException(404, "Text region not found.")
    try:
        edit = RegionEdit(region_id=region_id, action=action, text=text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    image_bytes = await request.body()
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Image exceeds the configured size limit.")
    if not image_bytes or ResultCache.hash_content(image_bytes) != previous.content_hash:
        raise HTTPException(409, "The source image changed. Translate it again before making corrections.")
    baseline = previous.result.model_copy(deep=True)
    baseline._rendered_image_bytes = None
    store.touch(job_id)
    job = store.create()
    job.content_hash = previous.content_hash
    task = asyncio.create_task(_run_job(
        job.id, image_bytes, baseline.source_url, None,
        correction=(baseline, edit),
    ))
    _track_task(task)
    job_tasks[job.id] = task
    task.add_done_callback(lambda _done, identifier=job.id: job_tasks.pop(identifier, None))
    return JobAccepted(id=job.id, status_url=f"/v1/jobs/{job.id}",
                       events_url=f"/v1/jobs/{job.id}/events", rendered_url=f"/v1/jobs/{job.id}/rendered",
                       cancel_url=f"/v1/jobs/{job.id}/cancel")


@app.post("/v1/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, object]:
    """Drop a queued job the page no longer needs.

    A job that is already processing keeps running so its result reaches the
    cache; abandoning it would waste the work already done.
    """
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    is_processing = getattr(runner, "is_processing", None)
    cancelled = job.stage == JobStage.QUEUED and not (
        is_processing is not None and is_processing(job_id)
    )
    if cancelled:
        _fail_job(
            job_id,
            "Cancelled because the Pixiv page no longer shows this image.",
            "cancelled",
        )
        task = job_tasks.pop(job_id, None)
        if task is not None:
            task.cancel()
    return {"id": job_id, "cancelled": cancelled, "stage": job.stage.value}


@app.get("/v1/jobs/{job_id}/rendered")
async def get_rendered_image(job_id: str) -> Response:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.rendered_image is None:
        raise HTTPException(
            status_code=409,
            detail="The rendered translation is not available yet.",
        )
    return Response(
        content=job.rendered_image,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/v1/jobs/{job_id}/events")
async def stream_job_events(job_id: str, request: Request) -> StreamingResponse:
    if store.get(job_id) is None:
        raise HTTPException(status_code=404, detail="Job not found.")

    async def events() -> AsyncIterator[str]:
        cursor = 0
        while True:
            if await request.is_disconnected():
                break
            job = store.get(job_id)
            if job is None:
                break
            store.touch(job_id)

            for event in job.events[cursor:]:
                cursor += 1
                data = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
                yield f"id: {event.sequence}\nevent: {event.stage.value}\ndata: {data}\n\n"

            if job.stage in {JobStage.COMPLETED, JobStage.FAILED} and cursor >= len(job.events):
                break
            await asyncio.sleep(0.15)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _run_job(
    job_id: str,
    image_bytes: bytes,
    source_url: str | None,
    download_ms: float | None,
    priority: JobPriority = JobPriority.VISIBLE,
    correction: tuple[TranslationResult, RegionEdit] | None = None,
) -> None:
    async def progress(stage: JobStage, message: str, value: float, payload: dict | None) -> None:
        event = store.add_event(job_id, stage, message, value, payload)
        if event.stage != stage:
            return
        record: dict[str, object] = {
            "event": "stage_transition",
            "job_id": job_id,
            "revision": event.sequence,
            "stage": event.stage.value,
            "message": event.message,
            "progress": event.progress,
            "cache_status": (
                "hit" if payload and payload.get("cache_hit") else "miss"
            ),
        }
        if stage == JobStage.RECOGNIZING and payload:
            record["ocr_diagnostics"] = payload
        _schedule_log(record)

    try:
        extra = {"correction": correction} if correction else {}
        outcome = await runner.process(
            image_bytes,
            source_url,
            progress,
            image_download_ms=download_ms,
            ticket=job_id,
            still_wanted=lambda: _still_wanted(job_id),
            timeout_seconds=settings.job_timeout_seconds,
            priority=priority,
            **extra,
        )
        result = outcome.result
        job = store.get(job_id)
        if job is None:
            return
        terminal_event = store.complete(
            job_id,
            result,
            outcome.rendered_image_bytes,
            (
                "Page ready; some regions need review (original Japanese retained)"
                if any(region.translation_status == "failed" for region in result.regions)
                else "Cached rendered translation is ready"
                if outcome.cache_hit and result.rendered_image_available
                else "Rendered translation is ready"
                if result.rendered_image_available
                else "Cached translation overlay is ready"
                if outcome.cache_hit
                else "Translation overlay is ready"
            ),
        )
        # The terminal snapshot is authoritative before any diagnostic formatting or I/O.
        _schedule_log(
            {
                "event": "terminal",
                "job_id": job_id,
                "revision": terminal_event.sequence,
                "stage": terminal_event.stage.value,
                "cache_status": "hit" if outcome.cache_hit else "miss",
                "outcome": "completed",
                "rendered_image_available": result.rendered_image_available,
            }
        )
        _track_task(asyncio.create_task(asyncio.to_thread(_write_diagnostics, job_id, outcome)))
    except JobAbandoned:
        _fail_job(
            job_id,
            "Skipped because the Pixiv page stopped waiting for this image. "
            "Translate it again to retry.",
            "abandoned",
        )
    except TimeoutError:
        message = (
            "Translation timed out after "
            f"{settings.job_timeout_seconds:g} seconds. Try this image again."
        )
        if store.get(job_id) is None:
            return
        event = store.fail(job_id, message)
        _schedule_log(
            {
                "event": "terminal",
                "job_id": job_id,
                "revision": event.sequence,
                "stage": event.stage.value,
                "outcome": "watchdog_timeout",
                "exception": message,
            },
            logging.ERROR,
        )
    except Exception as exc:
        if store.get(job_id) is None:
            return
        message = str(exc) or exc.__class__.__name__
        event = store.fail(job_id, message)
        _schedule_log(
            {
                "event": "terminal",
                "job_id": job_id,
                "revision": event.sequence,
                "stage": event.stage.value,
                "outcome": "failed",
                "exception": message,
                "exception_type": exc.__class__.__name__,
            },
            logging.ERROR,
        )


def _prune_result_cache() -> None:
    try:
        # Prune whichever cache the current runner serves results from.
        report = runner.result_cache.prune(
            obsolete_namespace=_from_another_pipeline_revision
        )
    except Exception as exc:
        # Cleanup is housekeeping; it must never keep the backend from starting.
        _write_log(logging.ERROR, {"event": "cache_prune", "exception": str(exc)})
        return
    _write_log(logging.INFO, {"event": "cache_prune", **asdict(report)})


def _from_another_pipeline_revision(namespace: str) -> bool:
    """Results cached under other settings become readable again when those
    settings return; results from another pipeline revision never do."""
    try:
        revision = json.loads(namespace).get("pipeline_revision")
    except (AttributeError, TypeError, ValueError):
        return True
    return revision != CACHE_PIPELINE_REVISION


def _still_wanted(job_id: str) -> bool:
    job = store.get(job_id)
    return (
        job is not None
        and job.stage not in TERMINAL_STAGES
        and time.monotonic() - job.last_seen <= ABANDONED_JOB_SECONDS
    )


def _publish_queue_position(job_id: str) -> None:
    """Refresh a queued job's message so a long wait never looks like a hang."""
    job = store.get(job_id)
    jobs_ahead = getattr(runner, "jobs_ahead", None)
    if job is None or job.stage != JobStage.QUEUED or jobs_ahead is None:
        return
    ahead = jobs_ahead(job_id)
    message = f"Waiting for {ahead} earlier page(s)"
    if ahead and message != job.message:
        store.add_event(job_id, JobStage.QUEUED, message, 0.0)


def _fail_job(job_id: str, message: str, outcome: str) -> None:
    job = store.get(job_id)
    if job is None or job.stage in TERMINAL_STAGES:
        return
    event = store.fail(job_id, message)
    _schedule_log(
        {
            "event": "terminal",
            "job_id": job_id,
            "revision": event.sequence,
            "stage": event.stage.value,
            "outcome": outcome,
        }
    )


def _track_task(task: asyncio.Task) -> None:
    active_tasks.add(task)

    def finished(done: asyncio.Task) -> None:
        active_tasks.discard(done)
        if done.cancelled():
            return
        try:
            done.exception()
        except Exception:
            # Logging and post-completion diagnostics are deliberately non-fatal.
            pass

    task.add_done_callback(finished)


def _schedule_log(record: dict[str, object], level: int = logging.INFO) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _track_task(loop.create_task(asyncio.to_thread(_write_log, level, record)))


def _write_log(level: int, record: dict[str, object]) -> None:
    diagnostics_logger.log(
        level,
        "PIXIV_AT_JOB %s",
        json.dumps(
            _without_binary(record),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )


def _without_binary(value: object) -> object:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<binary omitted>"
    if isinstance(value, dict):
        return {str(key): _without_binary(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_binary(item) for item in value]
    return value


def _write_diagnostics(job_id: str, outcome: RunOutcome) -> None:
    result = outcome.result
    _write_log(
        logging.INFO,
        {
            "event": "diagnostics",
            "job_id": job_id,
            "content_hash": outcome.content_hash,
            "cache_status": "hit" if outcome.cache_hit else "miss",
            "timings_ms": result.diagnostics.model_dump(exclude_none=True),
            "translation_model": result.translation_model,
            "regions": [
                {
                    "id": region.id,
                    "source_bbox": region.source_bbox.model_dump(),
                    "source_segment_bboxes": [
                        box.model_dump() for box in region.source_segment_bboxes
                    ],
                    "overlay_bbox": region.overlay_bbox.model_dump(),
                    "source_text": region.source_text,
                    "source_segments": region.source_segments,
                    "translated_text": region.translated_text,
                    "confidence": round(region.confidence, 4),
                    "orientation": region.orientation,
                    "recognition_provider": region.recognition_provider,
                    "bubble_bbox": (
                        region.bubble_bbox.model_dump()
                        if region.bubble_bbox is not None
                        else None
                    ),
                    "cleanup_mode": region.cleanup_mode,
                    "cover_confidence": region.cover_confidence,
                    "covered_pixels": region.covered_pixels,
                    "covered_segment_count": region.covered_segment_count,
                    "typeset_font_size": region.typeset_font_size,
                }
                for region in result.regions
            ],
        },
    )
