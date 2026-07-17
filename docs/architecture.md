# Architecture

## Runtime flow

```text
Pixiv DOM
  -> content script (discover image and manage overlay)
  -> service worker (authorized CDN fetch)
  -> POST /v1/jobs (raw image bytes)
  -> local staged pipeline
       detection -> reading order -> OCR -> translation -> inpainting hook
  -> GET /v1/jobs/{id}/events (SSE progress and result)
  -> normalized DOM overlay on the original image
```

## Why the first skeleton uses DOM overlays

The source report describes server-side rasterization, CSS overlays, and canvas
drawing. DOM overlays are the smallest non-destructive MVP: responses stay small,
text remains selectable, and the original image can be toggled instantly. The
normalized `BoundingBox` contract is renderer-independent, so a later canvas or
server-rendered image implementation will not require changing detection or OCR.

## Contracts

Each completed job returns the original image dimensions and ordered regions:

```json
{
  "image_width": 1200,
  "image_height": 1800,
  "source_url": "https://i.pximg.net/...",
  "regions": [
    {
      "id": "region-1",
      "bbox": { "x": 0.18, "y": 0.16, "width": 0.64, "height": 0.2 },
      "source_text": "...",
      "translated_text": "...",
      "confidence": 0.99,
      "orientation": "vertical"
    }
  ]
}
```

Coordinates are normalized to `[0, 1]`, allowing the extension to remap regions
whenever responsive layout changes the displayed image size.

## Replaceable backend boundaries

The protocols in `backend/src/pixiv_translate/pipeline.py` are the intended model
adapter points:

- `Detector`: replace `MockDetector` with a manga-specific YOLO/ONNX detector.
- `Recognizer`: replace `MockRecognizer` with MangaOCR or a fine-tuned visual
  language model. Cropping and padding belong in this adapter.
- `Translator`: send the ordered region batch as strict JSON to a cloud LLM or a
  local llama.cpp-compatible server. This boundary should also own chapter
  context, terminology, and retry/validation logic.
- `Inpainter`: the current client overlay does not require destructive cleanup.
  Add OpenCV threshold/inpaint for speech bubbles and a generative adapter for
  text over detailed art when a raster output mode is introduced.

## Production work still required

1. Implement and benchmark real model adapters.
2. Add chapter-level context and a durable job/cache store.
3. Detect exact artwork containers instead of relying on conservative image
   heuristics.
4. Add per-region editing, font fitting, bubble masks, and canvas/raster modes.
5. Add authentication and strict origin controls before any non-local deployment.
6. Add cancellation, GPU scheduling, telemetry, and model health checks.

