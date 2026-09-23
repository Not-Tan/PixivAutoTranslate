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
       -> style-aware merge of vertical lines into blocks
       -> reading order -> selective full-block Manga OCR
       -> TranslateGemma translation -> per-segment background reconstruction
       -> adaptive solid/gradient/inpaint/fallback covers -> fitted English -> PNG
  -> GET /v1/jobs/{id} (authoritative protocol-v3 polling snapshot)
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

`POST /v1/jobs` returns `protocol_version: 3` plus status, events, rendered
artifact, and cancel URLs. An optional `priority=prefetch` query marks a page
the extension translates ahead of the reader; it waits behind every page on
screen (`priority=visible`, the default). Older backends ignore the parameter.
`POST /v1/jobs/{id}/cancel` fails a job that is still
queued; a job that has started processing keeps running so its result is cached. The authoritative status response includes the current `stage`,
`message`, `progress`, monotonically increasing `revision`, UTC `updated_at`, and
either a terminal `result` or `error`. Every transition changes the revision.
The extension polls immediately and at 750-millisecond intervals with a
three-second request timeout; it does not use SSE for control flow.

Pixiv can briefly render the base artwork before hydrating a hash-selected reader
page. Auto-scans are therefore debounced, and image eligibility samples the
browser's painted element stack. Only the top artwork image receives an overlay;
covered base-page images remain hidden. Route-key changes destroy old overlays,
cancel their polling, and invalidate per-element source ownership.

With auto-translate on, `prefetch.js` derives the next pages from the furthest
page on screen by incrementing the `_pN_` number in its `img-master` URL, which
keeps the exact size variant and so the same content hash as the page shown
later. It submits them only once no page on screen is still working, keeps each
job alive with a 20-second poll, and stops after the CDN returns 404 past the
last page. Page flips within a work keep its prefetched jobs; leaving the work
cancels them.

**Translate all pages** in the popup runs the same machinery over a whole work.
`batch.js` orders the pages from the one on screen and wraps to the start, then
keeps at most three submissions outstanding, starting the next as each finishes.
The window matters: `POST /v1/jobs` has no admission control, so every
outstanding job pins a copy of the image in backend memory and costs a CDN
fetch, while more than one keeps the next image already downloaded when the
single processing slot frees. Batch pages are submitted at `priority=prefetch`,
so the page on screen still preempts them and reading stays responsive; an
active run supersedes the lookahead prefetcher, which would otherwise submit the
same pages. The page count comes from the `meta#meta-preload-data` tag when it
still names the work being read, otherwise from
`/ajax/illust/{id}/pages`; page *URLs* are still derived by incrementing `_pN_`
on the displayed image, because that is what guarantees the bytes, and so the
cache entry, match what the reader loads later. Without a count the run scans
forward until the CDN returns 404, then sweeps the pages the reader has already
passed. Its jobs poll every 1.5 seconds rather than the prefetcher's 20, because
the window only refills when a poll observes a terminal stage, and a work of
cached pages would otherwise crawl. An in-page chip reports progress and stops
the run; a page already processing when it is stopped still finishes into the
cache.

Each completed job returns the original image dimensions and ordered regions:

```json
{
  "image_width": 1200,
  "image_height": 1800,
  "source_url": "https://i.pximg.net/...",
  "translation_model": "translategemma:12b-it-q4_K_M",
  "rendered_image_available": true,
  "regions": [
    {
      "id": "region-1",
      "source_bbox": { "x": 0.18, "y": 0.16, "width": 0.18, "height": 0.62 },
      "overlay_bbox": { "x": 0.1, "y": 0.16, "width": 0.34, "height": 0.62 },
      "source_text": "...",
      "source_segments": ["right column", "left column"],
      "source_segment_bboxes": [
        { "x": 0.26, "y": 0.16, "width": 0.08, "height": 0.62 },
        { "x": 0.18, "y": 0.16, "width": 0.07, "height": 0.62 }
      ],
      "translated_text": "...",
      "confidence": 0.99,
      "orientation": "vertical",
      "recognition_provider": "mangaocr",
      "bubble_bbox": { "x": 0.14, "y": 0.12, "width": 0.25, "height": 0.7 },
      "cleanup_mode": "gradient_cover",
      "cover_confidence": 0.84,
      "covered_pixels": 8132,
      "covered_segment_count": 2,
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
    "ocr_detection_passes": 1,
    "ocr_recognition_ms": 441.3,
    "ocr_recognition_crops": 5,
    "ocr_recognition_model": "PP-OCRv5_server_rec",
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
    "translation_model": "translategemma:12b-it-q4_K_M",
    "translation_repair_count": 0,
    "translation_prime_ms": 612.4,
    "translation_prompt_tokens": 184,
    "translation_output_tokens": 71,
    "translation_tokens_per_second": 19.4,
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
`source_segments` preserves every original OCR string, and
`source_segment_bboxes` preserves the matching original column geometry, while
`source_text` joins them with line breaks for a single contextual translation request. A bounded
union width prevents transitive neighbor chains from merging unrelated columns
across the image. HSV signatures measure dark and colored ink around white glyph
cores. Side-by-side columns merge only when their signatures agree; stacked
fragments additionally require a gap no greater than 2% of image height,
confident signatures, and cosine similarity of at least `0.78`.

When enabled, Manga OCR is a verification stage, not a second detector.
PaddleOCR still detects and recognizes every line quickly; the pipeline first
merges those lines into complete blocks, then selects blocks below `0.55` Paddle
confidence, below `0.75` Japanese density, with an embedded ASCII letter/digit,
or with a one-edit katakana near-match from the terminology glossary. Up to four
suspicious blocks can be verified per page. Vertical orientation alone is not evidence. Manga OCR sees an
expanded original-resolution block crop in its natural orientation. Accepted
output replaces `source_text`, sets `recognition_provider` to `mangaocr`, and
keeps the Paddle strings in `source_segments` for diagnosis. Replacement requires
multiple Japanese characters, sufficient Japanese density, and credible Paddle
confidence when Paddle itself found no Japanese. A plausible output-length ratio
and stronger Paddle/Manga agreement are required before replacement, including
for short mixed-script names. Low-evidence output, load
failures, and inference failures retain the Paddle result. A consensus guard also
retains a high-confidence Japanese Paddle reading when Manga OCR substantially
disagrees with it. Tiny and low-confidence final blocks are filtered before they
can trigger cleanup or translation.

For raster output, cleanup first searches around `source_bbox`. Long, dark,
parallel borders identify rectangular narration panels; thresholded light-region
components identify conservative speech-bubble interiors. The chosen container
becomes `bubble_bbox`. Local foreground/background contrast produces a glyph
mask, morphological closing joins stroke fragments, and dilation covers
anti-aliased edges. Textured candidates are rejected using interior variance,
saturation, edge density, and component boundaries. Every member of
`source_segment_bboxes` receives its own small adaptive cover: uniform
containers use `solid_cover`, clean surrounding rings fit a per-channel 2D plane
for `gradient_cover`, and a safe white-core/colored-outline mask is sent to an
isolated one-worker OpenCV Telea subprocess for `inpainted_cover`. Cleanup has a
two-second deadline. Unsafe segmentation or a worker failure uses the locally
fitted opaque `fallback_cover`; it never leaves Japanese visible. Expanded
patches merge when they overlap, feather over 4–8 pixels, and are all applied
before any English is drawn.

The server typesetter normalizes translated whitespace, preserves complete
words, and binary-searches for the largest TrueType font that fits the padded
container. Short text is centered; longer paragraphs are left aligned. The DOM
fallback retains its independent browser-side fit algorithm and resize observer.

The service worker measures CDN download time before submission. PaddleOCR's
detector receives a Lanczos-resized copy capped at a 1920-pixel longest side.
When a source produces at most twelve boxes, two overlapping left/right tile passes
run at a 1600-pixel longest side. Their boxes are mapped back into full-image
coordinates and deduplicated before recognition. Pages with ordinary detection
density still use one pass.
Detection polygons are normalized, mapped onto the original image, and cropped;
only those full-resolution crops are batched through the recognizer. Detector and
recognizer calls are timed independently, while resize, crop, postprocessing, and
payload conversion are reported as `ocr_other_ms`.

The application lifespan prewarms both Paddle OCR modules, the optional Manga
OCR model, and TranslateGemma 12B Q4 with the same chat context/options used for
inference. Translation and preload
requests include a configurable 30-minute `keep_alive`. Ollama's nanosecond
duration fields are converted to milliseconds and reported alongside wall-clock
translation time. The server logs a structured source/translation report, and
the content script exposes equivalent tables in the Pixiv page's developer
console, including the recognition provider chosen for each block.

The job store is bounded so a whole-work run cannot grow it without limit: each
record holds its rendered PNG, so every submission first drops finished jobs
last polled more than 900 seconds ago and then, past 64 retained finished jobs,
the least recently polled. Queued and processing jobs are never dropped, and
both limits are far beyond the seconds a client needs between reading a terminal
snapshot and fetching its PNG. `GET /health` reports the retained counts and
bytes.

Job execution is bounded by a 600-second watchdog that starts when the job
acquires the processing permit, not when it is submitted; on expiry the job is
cancelled and releases the permit. The store attaches the result
and rendered PNG before publishing the `completed` revision. Structured rotating
logs under `.cache/logs` are scheduled only after state publication and execute
off the event loop, so blocked or failed diagnostics cannot conceal a terminal
snapshot. A PNG fetch/decode failure is separately bounded to ten seconds in the
extension and resolves to DOM regions with a non-blocking warning.

`TranslationRunner` owns a single processing slot around pipeline execution. This
prevents auto-translate from running multiple CPU-heavy images at once. Waiting
jobs are ordered by priority (pages on screen before prefetched pages) and then
by arrival; a running job is never interrupted. A cache
hit that needs no rendering returns before the queue, so finished pages never
wait behind queued work. Queued jobs report their position as `Waiting for N
earlier page(s)`. When a job reaches the slot, it is skipped if it was
cancelled or if no client has polled it for 180 seconds. Successful results are persisted as versioned JSON plus a rendered PNG by
a namespaced SHA-256 content hash and indexed by source URL in memory. Duplicate
jobs that arrived while the first was running wait for it, then reuse both the
cached result and its PNG without rerunning OCR, translation, cleanup, or
typesetting. Cache variants contain the TranslateGemma model digest;
the namespace also contains an explicit pipeline revision so a backend update
ignores obsolete OCR/rendering results. Application startup deletes those
entries, older cache formats, and damaged files, then evicts the least recently
used pages beyond `PIXIV_AT_RESULT_CACHE_MAX_MB`; every new result enforces the
same limit. Results from other settings in the current revision are kept.

## Implemented backend providers

The backend selects providers from environment variables and initializes heavy
models lazily:

- `mock` OCR returns one deterministic region for zero-download development.
- `paddleocr` runs the PP-OCRv5 mobile detector and server recognizer through
  ONNX Runtime, converts boxes to normalized coordinates, and keeps inference off
  the async server loop.
- Optional `mangaocr` verification re-recognizes low-confidence,
  low-Japanese-density, embedded-ASCII, or glossary-near-matched block crops, preserves
  Paddle text for diagnostics, and safely falls back on missing/suspicious
  output.
- `mock` translation returns a clearly marked placeholder.
- `ollama` sends every page region through TranslateGemma 12B's single-user,
  numbered-marker template, deterministically normalizes one-edit katakana
  glossary near-matches without changing retained OCR diagnostics, injects
  relevant terminology, validates exact IDs, glossary spellings, and English completeness, and
  retries deficient regions once before failing clearly. Every prompt begins
  with the same fixed instructions. Before each page, a one-token raw
  `/api/generate` request that ends at those instructions leaves a llama.cpp
  context checkpoint inside the shared prefix, so the page prompt resumes from
  it instead of re-reading them. Priming runs only when the model's chat
  template is Gemma's, and a failed prime never fails the page.
- Optional `cleanup` uses NumPy/Pillow for analysis and an isolated, bounded
  OpenCV subprocess for Telea inpainting, never loading OpenCV into PaddleOCR's
  process.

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
