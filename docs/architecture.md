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
      "source_bbox": { "x": 0.18, "y": 0.16, "width": 0.18, "height": 0.62 },
      "overlay_bbox": { "x": 0.1, "y": 0.16, "width": 0.34, "height": 0.62 },
      "source_text": "...",
      "source_segments": ["right column", "left column"],
      "translated_text": "...",
      "confidence": 0.99,
      "orientation": "vertical"
    }
  ],
  "diagnostics": {
    "image_download_ms": 214.5,
    "image_decode_ms": 18.2,
    "ocr_model_load_ms": 0.0,
    "ocr_detection_ms": 823.7,
    "ocr_recognition_ms": 441.3,
    "ocr_other_ms": 92.4,
    "ocr_total_ms": 1357.4,
    "translation_total_ms": 8031.2,
    "ollama_total_ms": 8014.8,
    "ollama_model_load_ms": 2.1,
    "ollama_prompt_eval_ms": 124.6,
    "ollama_eval_ms": 7888.1,
    "backend_pipeline_ms": 9411.6
  }
}
```

Coordinates are normalized to `[0, 1]`, allowing the extension to remap regions
whenever responsive layout changes the displayed image size. `source_bbox` is the
exact OCR/block union. `overlay_bbox` is the display rectangle; vertical blocks
expand horizontally toward a readable paragraph aspect ratio, remain centered
when space permits, and shift inward rather than crossing an image edge.

Before translation, connected vertical OCR regions are grouped into text blocks.
Columns are ordered right-to-left, fragments within a column are ordered
top-to-bottom, and the block receives the union of its member bounding boxes.
`source_segments` preserves every original OCR string while `source_text` joins
them with line breaks for a single contextual translation request.

The service worker measures CDN download time before submission. PaddleOCR's
actual detector and recognizer iterators are timed independently; remaining
preprocessing, crop, postprocessing, and payload-conversion time is reported as
`ocr_other_ms`. Ollama's nanosecond duration fields are converted to milliseconds
and reported alongside wall-clock translation time. The server logs a structured
source/translation report, and the content script exposes equivalent tables in
the Pixiv page's developer console.

## Implemented backend providers

The backend selects providers from environment variables and initializes heavy
models lazily:

- `mock` OCR returns one deterministic region for zero-download development.
- `paddleocr` runs PP-OCRv5 mobile detection and recognition through ONNX Runtime,
  converts boxes to normalized coordinates, and keeps inference off the async
  server loop.
- `mock` translation returns a clearly marked placeholder.
- `ollama` sends all ordered page regions together and validates structured JSON
  before mapping translations back to boxes. Its URL is restricted to loopback.

`TextExtractor` and `Translator` remain protocol boundaries, so a manga-specific
YOLO/MangaOCR path or another language-model provider can be added without
changing the job API.

Future provider work:

- Benchmark the general PP-OCRv5 path against a dedicated manga model.
- Add chapter context, terminology, retries, and translation caching.
- Add OpenCV threshold/inpaint for speech bubbles and a generative adapter for
  text over detailed art when a raster output mode is introduced. The current
  client overlay does not require destructive cleanup.

## Production work still required

1. Benchmark the PaddleOCR adapter on representative Pixiv artwork.
2. Add chapter-level context and a durable job/cache store.
3. Detect exact artwork containers instead of relying on conservative image
   heuristics.
4. Add per-region editing, font fitting, bubble masks, and canvas/raster modes.
5. Add authentication and strict origin controls before any non-local deployment.
6. Add cancellation, GPU scheduling, telemetry, and model health checks.
