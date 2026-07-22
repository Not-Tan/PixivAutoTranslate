from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse

from .cache import ResultCache
from .config import Settings
from .factory import build_pipeline
from .job_logging import configure_job_logger
from .jobs import JobStore
from .models import JobAccepted, JobSnapshot, JobStage
from .protocol import BACKEND_VERSION, CACHE_PIPELINE_REVISION, PROTOCOL_VERSION
from .runner import RunOutcome, TranslationRunner


settings = Settings.from_env()
MAX_IMAGE_BYTES = settings.max_image_mb * 1024 * 1024
store = JobStore()
pipeline = build_pipeline(settings)
glossary = getattr(pipeline, "glossary", None)
diagnostics_logger = configure_job_logger(settings.log_dir)
active_tasks: set[asyncio.Task] = set()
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
    },
    sort_keys=True,
)
result_cache = ResultCache(settings.result_cache_dir, namespace=cache_namespace)
runner = TranslationRunner(pipeline, result_cache)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    prewarm_status.update(await pipeline.prewarm())
    _schedule_log({"event": "prewarm", "providers": prewarm_status})
    yield


app = FastAPI(
    title="Pixiv AutoTranslate Backend",
    version=BACKEND_VERSION,
    description="Local OCR, translation, cleanup, and typesetting pipeline.",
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
        "translation_model": settings.ollama_model,
        "glossary_path": settings.glossary_path,
        "glossary_terms": len(getattr(glossary, "entries", ())),
        "glossary_digest": getattr(glossary, "digest", None),
        "raster_rendering_enabled": settings.raster_rendering_enabled,
        "prewarm": prewarm_status,
        "processing_limit": 1,
    }


@app.post("/v1/jobs", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def create_job(
    request: Request,
    source_url: str | None = Query(default=None, max_length=4096),
    download_ms: float | None = Query(default=None, ge=0, le=600_000),
    translation_mode: str | None = Query(default=None),
) -> JobAccepted:
    if translation_mode is not None and translation_mode.lower() != "quality":
        raise HTTPException(
            status_code=409,
            detail=(
                "Fast mode was removed in Pixiv AutoTranslate 0.4.1. Restart the "
                "backend, reload extension 0.4.1, and fully refresh every Pixiv tab."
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
    _schedule_log(
        {
            "event": "stage_transition",
            "job_id": job.id,
            "revision": job.revision,
            "stage": job.stage.value,
            "progress": job.progress,
            "cache_status": "unknown",
        }
    )
    _track_task(
        asyncio.create_task(
            _run_job(job.id, image_bytes, source_url, download_ms)
        )
    )
    return JobAccepted(
        id=job.id,
        status_url=f"/v1/jobs/{job.id}",
        events_url=f"/v1/jobs/{job.id}/events",
        rendered_url=f"/v1/jobs/{job.id}/rendered",
    )


@app.get("/v1/jobs/{job_id}", response_model=JobSnapshot)
async def get_job(job_id: str) -> JobSnapshot:
    snapshot = store.snapshot(job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return snapshot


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
        processing_task = asyncio.create_task(
            runner.process(
                image_bytes,
                source_url,
                progress,
                image_download_ms=download_ms,
            )
        )
        _track_task(processing_task)
        outcome = await asyncio.wait_for(
            asyncio.shield(processing_task),
            timeout=settings.job_timeout_seconds,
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
                "Cached rendered translation is ready"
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
