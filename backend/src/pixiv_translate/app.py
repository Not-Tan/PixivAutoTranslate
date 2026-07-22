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
from .jobs import JobStore
from .models import JobAccepted, JobSnapshot, JobStage
from .runner import TranslationRunner


settings = Settings.from_env()
MAX_IMAGE_BYTES = settings.max_image_mb * 1024 * 1024
store = JobStore()
pipeline = build_pipeline(settings)
diagnostics_logger = logging.getLogger("uvicorn.error")
active_tasks: set[asyncio.Task] = set()
prewarm_status: dict[str, str] = {
    "ocr": "pending",
    "manga_ocr": "pending" if settings.manga_ocr_enabled else "disabled",
    "translator": "pending",
}

cache_namespace = json.dumps(
    {
        "ocr_provider": settings.ocr_provider,
        "ocr_detection_max_side": settings.ocr_detection_max_side,
        "manga_ocr_enabled": settings.manga_ocr_enabled,
        "manga_ocr_model": settings.manga_ocr_model,
        "manga_ocr_confidence_threshold": settings.manga_ocr_confidence_threshold,
        "manga_ocr_padding_ratio": settings.manga_ocr_padding_ratio,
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
    diagnostics_logger.info(
        "PIXIV_AT_PREWARM %s", json.dumps(prewarm_status, ensure_ascii=False)
    )
    yield


app = FastAPI(
    title="Pixiv AutoTranslate Backend",
    version="0.1.0",
    description="Local staged translation pipeline skeleton.",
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
        "ocr_provider": settings.ocr_provider,
        "translator_provider": settings.translator_provider,
        "raster_rendering_enabled": settings.raster_rendering_enabled,
        "prewarm": prewarm_status,
        "processing_limit": 1,
    }


@app.post("/v1/jobs", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def create_job(
    request: Request,
    source_url: str | None = Query(default=None, max_length=4096),
    download_ms: float | None = Query(default=None, ge=0, le=600_000),
) -> JobAccepted:
    content_type = request.headers.get("content-type", "")
    if not (content_type.startswith("image/") or content_type == "application/octet-stream"):
        raise HTTPException(status_code=415, detail="Request body must contain image bytes.")

    image_bytes = await request.body()
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Image body is empty.")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds the configured size limit.")

    job = store.create()
    task = asyncio.create_task(
        _run_job(job.id, image_bytes, source_url, download_ms)
    )
    active_tasks.add(task)
    task.add_done_callback(active_tasks.discard)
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
        store.add_event(job_id, stage, message, value, payload)
        if stage == JobStage.RECOGNIZING and payload is not None:
            diagnostics_logger.info(
                "PIXIV_AT_OCR %s",
                json.dumps(
                    {"job_id": job_id, **payload},
                    ensure_ascii=False,
                ),
            )

    try:
        outcome = await runner.process(
            image_bytes,
            source_url,
            progress,
            image_download_ms=download_ms,
        )
        result = outcome.result
        job = store.get(job_id)
        if job is None:
            return
        job.result = result
        job.rendered_image = outcome.rendered_image_bytes
        diagnostics_logger.info(
            "PIXIV_AT_DIAGNOSTICS %s",
            json.dumps(
                {
                    "job_id": job_id,
                    "source_url": result.source_url,
                    "content_hash": outcome.content_hash,
                    "cache_hit": outcome.cache_hit,
                    "timings_ms": result.diagnostics.model_dump(exclude_none=True),
                    "regions": [
                        {
                            "id": region.id,
                            "source_bbox": region.source_bbox.model_dump(),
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
                            "text_mask_pixels": region.text_mask_pixels,
                            "typeset_font_size": region.typeset_font_size,
                        }
                        for region in result.regions
                    ],
                },
                ensure_ascii=False,
            ),
        )
        store.add_event(
            job_id,
            JobStage.COMPLETED,
            (
                "Cached rendered translation is ready"
                if outcome.cache_hit and result.rendered_image_available
                else "Rendered translation is ready"
                if result.rendered_image_available
                else "Cached translation overlay is ready"
                if outcome.cache_hit
                else "Translation overlay is ready"
            ),
            1.0,
            {"result": result.model_dump(mode="json")},
        )
    except Exception as exc:
        job = store.get(job_id)
        if job is None:
            return
        job.error = str(exc)
        store.add_event(job_id, JobStage.FAILED, str(exc), 1.0)
