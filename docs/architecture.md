# Architecture

## Runtime flow

```text
Pixiv DOM
  -> content script (discover image and manage overlay)
  -> service worker (authorized CDN fetch)
  -> POST /v1/jobs (raw image bytes)
  -> serialized runner (content cache lookup; one active image)
  -> local staged pipeline on a cache miss
       resized detection -> original-resolution crop OCR
       -> merge vertical lines into blocks
       -> reading order -> selective full-block Manga OCR
       -> translation -> container detection -> text mask
       -> safe mask cleanup/cover -> fitted English typesetting -> PNG
  -> GET /v1/jobs/{id} (authoritative protocol-v2 polling snapshot)
  -> GET /v1/jobs/{id}/events (diagnostic/backward-compatible SSE)
  -> GET /v1/jobs/{id}/rendered (cleaned/typeset PNG)
  -> raster overlay, with normalized DOM regions as fallback
```

## Raster output with a DOM fallback

The backend now produces a server-rendered PNG while retaining normalized DOM
regions as a fallback. The extension places the PNG over the untouched Pixiv
image, so it remains instantly toggleable. The DOM path is used when cleanup is
disabled or the rendered endpoint cannot be loaded; it also keeps the response
contract useful to future canvas and editing interfaces.

## Contracts

`POST /v1/jobs` returns `protocol_version: 2` plus status, events, and rendered
artifact URLs. The authoritative status response includes the current `stage`,
`message`, `progress`, monotonically increasing `revision`, UTC `updated_at`, and
either a terminal `result` or `error`. Every transition changes the revision.
The extension polls immediately and at 750-millisecond intervals with a
three-second request timeout; it does not use SSE for control flow.

Each completed job returns the original image dimensions and ordered regions:

```json
{
  "image_width": 1200,
  "image_height": 1800,
  "source_url": "https://i.pximg.net/...",
  "rendered_image_available": true,
  "regions": [
    {
      "id": "region-1",
      "source_bbox": { "x": 0.18, "y": 0.16, "width": 0.18, "height": 0.62 },
      "overlay_bbox": { "x": 0.1, "y": 0.16, "width": 0.34, "height": 0.62 },
      "source_text": "...",
      "source_segments": ["right column", "left column"],
      "translated_text": "...",
      "confidence": 0.99,
      "orientation": "vertical",
      "recognition_provider": "mangaocr",
      "bubble_bbox": { "x": 0.14, "y": 0.12, "width": 0.25, "height": 0.7 },
      "cleanup_mode": "masked",
      "text_mask_pixels": 8132,
      "typeset_font_size": 22
    }
  ],
  "diagnostics": {
    "cache_hit": false,
    "cache_lookup_ms": 0.4,
    "image_download_ms": 214.5,
    "image_decode_ms": 18.2,
    "ocr_model_load_ms": 0.0,
    "ocr_detection_ms": 823.7,
    "ocr_detection_input_width": 1200,
    "ocr_detection_input_height": 1800,
    "ocr_recognition_ms": 441.3,
    "ocr_recognition_crops": 5,
    "ocr_other_ms": 92.4,
    "ocr_total_ms": 1357.4,
    "manga_ocr_model_load_ms": 2314.8,
    "manga_ocr_inference_ms": 713.2,
    "manga_ocr_total_ms": 3028.7,
    "manga_ocr_selected_blocks": 1,
    "manga_ocr_refined_blocks": 1,
    "manga_ocr_fallback_blocks": 0,
    "translation_total_ms": 8031.2,
    "ollama_total_ms": 8014.8,
    "ollama_model_load_ms": 2.1,
    "ollama_prompt_eval_ms": 124.6,
    "ollama_eval_ms": 7888.1,
    "bubble_detection_ms": 18.4,
    "text_mask_ms": 6.2,
    "cleanup_ms": 24.1,
    "typesetting_ms": 9.8,
    "raster_encoding_ms": 41.3,
    "raster_total_ms": 99.8,
    "rendered_image_bytes": 921044,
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

When enabled, Manga OCR is a selective second recognition stage, not a second
detector. PaddleOCR still detects and recognizes every line quickly; the pipeline
first merges those lines into complete blocks, then sends only vertical blocks or
blocks below the configured confidence threshold to Manga OCR. Manga OCR sees an
expanded original-resolution block crop in its natural orientation. Accepted
output replaces `source_text`, sets `recognition_provider` to `mangaocr`, and
keeps the Paddle strings in `source_segments` for diagnosis. Non-Japanese output,
load failures, and inference failures retain the Paddle result. A consensus
guard also retains a high-confidence Japanese Paddle reading when Manga OCR
substantially disagrees with it.

For raster output, cleanup first searches around `source_bbox`. Long, dark,
parallel borders identify rectangular narration panels; thresholded light-region
components identify conservative speech-bubble interiors. The chosen container
becomes `bubble_bbox`. Local foreground/background contrast produces a glyph
mask, morphological closing joins stroke fragments, and dilation covers
anti-aliased edges. The renderer replaces only masked pixels with the detected
container color. If a reliable container is not found, it uses `overlay_bbox`
with an opaque rounded cover, avoiding destructive edits over detailed art.

The server typesetter normalizes translated whitespace, preserves complete
words, and binary-searches for the largest TrueType font that fits the padded
container. Short text is centered; longer paragraphs are left aligned. The DOM
fallback retains its independent browser-side fit algorithm and resize observer.

The service worker measures CDN download time before submission. PaddleOCR's
detector receives a Lanczos-resized copy capped at a 1920-pixel longest side.
Detection polygons are normalized, mapped onto the original image, and cropped;
only those full-resolution crops are batched through the recognizer. Detector and
recognizer calls are timed independently, while resize, crop, postprocessing, and
payload conversion are reported as `ocr_other_ms`.

The application lifespan prewarms both Paddle OCR modules, the optional Manga
OCR model, and sends Ollama an empty generate request. Translation and preload
requests include a configurable 30-minute `keep_alive`. Ollama's nanosecond
duration fields are converted to milliseconds and reported alongside wall-clock
translation time. The server logs a structured source/translation report, and
the content script exposes equivalent tables in the Pixiv page's developer
console, including the recognition provider chosen for each block.

Job execution is bounded by a 600-second watchdog. The store attaches the result
and rendered PNG before publishing the `completed` revision. Structured rotating
logs under `.cache/logs` are scheduled only after state publication and execute
off the event loop, so blocked or failed diagnostics cannot conceal a terminal
snapshot. A PNG fetch/decode failure is separately bounded to ten seconds in the
extension and resolves to DOM regions with a non-blocking warning.

`TranslationRunner` owns a one-permit semaphore around cache lookup and pipeline
execution. This prevents auto-translate from running multiple CPU-heavy images at
once. Successful results are persisted as versioned JSON plus a rendered PNG by
a namespaced SHA-256 content hash and indexed by source URL in memory. Duplicate
jobs that arrived while the first was running wait for it, then reuse both the
cached result and its PNG without rerunning OCR, translation, cleanup, or
typesetting.

## Implemented backend providers

The backend selects providers from environment variables and initializes heavy
models lazily:

- `mock` OCR returns one deterministic region for zero-download development.
- `paddleocr` runs separate PP-OCRv5 mobile detector and recognizer modules through
  ONNX Runtime, converts boxes to normalized coordinates, and keeps inference off
  the async server loop.
- Optional `mangaocr` refinement re-recognizes merged vertical or low-confidence
  block crops, preserves Paddle text for diagnostics, and safely falls back on
  missing/suspicious output.
- `mock` translation returns a clearly marked placeholder.
- `ollama` sends all ordered page regions together and validates structured JSON
  before mapping translations back to boxes. Its URL is restricted to loopback.
- Optional `cleanup` uses bounded NumPy/Pillow operations for container analysis,
  contrast masks, background replacement, fitted TrueType typesetting, and PNG
  encoding. It does not start OpenCV native workers alongside PaddleOCR.

`TextExtractor`, `BlockRefiner`, `Translator`, and the raster renderer remain
separate boundaries, so another detector, manga recognizer, language-model
provider, or cleanup strategy can be added without changing the job API.

Future provider work:

- Benchmark and tune the Paddle/Manga OCR selection threshold on representative
  Pixiv artwork.
- Add chapter context, terminology, retries, and translation caching.
- Benchmark the heuristic container/mask path against a learned bubble and text
  segmentation model; reserve a generative adapter for text over detailed art.

## Production work still required

1. Benchmark the PaddleOCR adapter on representative Pixiv artwork.
2. Add chapter-level context and a durable job/cache store.
3. Detect exact artwork containers instead of relying on conservative image
   heuristics.
4. Add per-region editing and learned bubble/text masks for difficult artwork.
5. Add authentication and strict origin controls before any non-local deployment.
6. Add cancellation, GPU scheduling, telemetry, and model health checks.
