# Pixiv AutoTranslate

An end-to-end skeleton for the in-browser manga translation system described in
`Pixiv Image Translation Program.pdf`.

The repository uses replaceable AI stages. It starts in a zero-download mock mode,
and includes opt-in PaddleOCR detection/recognition plus contextual translation
through a local Ollama server.

## What is included

- `extension/`: a build-free Manifest V3 extension for Pixiv.
- `backend/`: a local FastAPI service with protocol-v2 job snapshots and a
  backward-compatible Server-Sent Events diagnostic stream.
- `docs/architecture.md`: component boundaries and the real-model integration
  points.

The extension observes dynamically inserted Pixiv images, asks its service worker
to retrieve the image, submits the bytes to the local API, and renders normalized
translation regions as either a cleaned/typeset raster or non-destructive DOM
overlays. The API runs a configurable staged pipeline matching the report:
detection, reading-order analysis, OCR, contextual translation, safe text
masking, and typesetting.

Overlay text is fitted to each display box at runtime. The renderer keeps words
intact, selects the largest readable font that fits, and recalculates the layout
when Pixiv resizes an artwork.

## Quick start

### 1. Start the local backend

Python 3.11 or newer is recommended.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .
uvicorn pixiv_translate.app:app --app-dir src --reload
```

The API starts at `http://127.0.0.1:8000`. Check
`http://127.0.0.1:8000/health` before loading the extension.

### 2. Load the extension

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Choose **Load unpacked** and select the `extension/` directory.
4. Open a Pixiv artwork page and use the extension popup to translate visible
   artwork.

Auto-translation is off by default. The mock backend returns a clearly labeled
demo region.

## Enable local OCR and translation

PaddleOCR is an optional dependency because its first installation and model
download are substantially larger than mock mode.

```powershell
cd backend
.venv\Scripts\Activate.ps1
python -m pip install -e ".[local-ocr]"
Copy-Item .env.example .env
```

Edit `.env` and set:

```dotenv
PIXIV_AT_OCR_PROVIDER=paddleocr
PIXIV_AT_MODEL_CACHE_DIR=.models
PIXIV_AT_OCR_DETECTION_MAX_SIDE=1920
PIXIV_AT_OCR_RECOGNITION_BATCH_SIZE=8
PIXIV_AT_TRANSLATOR_PROVIDER=ollama
PIXIV_AT_OLLAMA_MODEL=your-installed-model-name
PIXIV_AT_OLLAMA_KEEP_ALIVE=30m
PIXIV_AT_RESULT_CACHE_DIR=.cache/results
PIXIV_AT_JOB_TIMEOUT_SECONDS=600
PIXIV_AT_LOG_DIR=.cache/logs
```

Install Ollama, pull a translation-capable model of your choice, then start both
Ollama and the backend:

```powershell
uvicorn pixiv_translate.app:app --app-dir src --reload --env-file .env
```

The first PaddleOCR-enabled backend startup downloads the lightweight PP-OCRv5
detection and recognition models into the ignored `.models` directory. Later
inference stays local. To validate OCR before setting up Ollama, leave
`PIXIV_AT_TRANSLATOR_PROVIDER=mock`.

### Optional Manga OCR refinement

PaddleOCR remains the fast detector and first-pass recognizer. For better manga
text recognition, install the Manga OCR extra and enable the selective refiner:

```powershell
cd backend
python -m pip install -e ".[local-ocr,manga-ocr,cleanup]"
```

```dotenv
PIXIV_AT_MANGA_OCR_ENABLED=true
PIXIV_AT_MANGA_OCR_MODEL=kha-white/manga-ocr-base
PIXIV_AT_MANGA_OCR_FORCE_CPU=true
PIXIV_AT_MANGA_OCR_CONFIDENCE_THRESHOLD=0.78
PIXIV_AT_MANGA_OCR_PADDING_RATIO=0.01
```

After PaddleOCR lines are merged, Manga OCR re-recognizes only vertical blocks
or blocks below the configured Paddle confidence threshold. It receives the
complete original-resolution block crop without rotation, preserving multi-line
and vertical context. A Manga OCR result is accepted only when it contains
Japanese text; missing models, inference errors, or suspicious non-Japanese
output fall back to the original Paddle text without failing the job. A
high-confidence Japanese Paddle result is also retained when the two recognizers
substantially disagree, preventing the specialist pass from regressing clean
printed text.

The first enablement downloads an additional model of roughly 400 MB. It is
prewarmed at backend startup and stored under `.models/huggingface`; CPU
inference adds work only for selected blocks. Restart the backend after enabling
it.

### Raster cleanup and typesetting

Install the `cleanup` extra shown above and enable the rendered-image path:

```dotenv
PIXIV_AT_RASTER_RENDERING_ENABLED=true
PIXIV_AT_TYPESETTING_FONT_PATH=C:\Windows\Fonts\arial.ttf
PIXIV_AT_INPAINT_RADIUS=3
```

`PIXIV_AT_INPAINT_RADIUS` is retained as a backward-compatible setting name; it
now controls glyph-mask expansion and does not invoke an inpainting engine.

The renderer searches around each OCR block for a light connected speech-bubble
interior or the long dark borders of a narration panel. It builds a local
contrast mask for the Japanese glyphs, expands the mask to include anti-aliased
edges, and replaces only those masked pixels with the detected container color.
English is word-wrapped and fitted into the container with a real TrueType font.
If no safe container can be established, it uses the wider `overlay_bbox` and an
opaque rounded cover instead of modifying detailed artwork. Cleanup intentionally
uses bounded Pillow/NumPy operations rather than OpenCV native workers so it can
run safely alongside PaddleOCR on Windows.

Completed jobs expose a PNG at `/v1/jobs/{id}/rendered`. The extension displays
that PNG over the original Pixiv image, so **Show translations** still toggles the
result instantly. If raster loading fails or rendering is disabled, the existing
DOM overlays remain the fallback and a small warning identifies the degraded
display mode. PNG download and decoding share a ten-second timeout.

The backend prewarms the configured PaddleOCR modules, optional Manga OCR
refiner, and Ollama during application startup, so `Application startup complete`
appears after the warmup attempt. `GET /health` reports each provider as `ready`,
`disabled`, or includes its prewarm error. Warmup failures are non-fatal so
configuration problems can still be inspected.

## Performance behavior

- Large artwork is resized so its longest detection side is 1920 pixels by
  default. Detected coordinates stay normalized against the full image.
- Recognition receives only padded text-region crops from the original image;
  vertical crops are rotated for the recognizer and processed in batches of 8.
- Ollama translation and preload requests use `keep_alive: "30m"`, avoiding the
  normal five-minute inactive unload during a reading session.
- One expensive image pipeline runs at a time. Additional auto-translate jobs
  remain queued instead of competing for CPU and memory.
- Completed results and their rendered PNGs are cached together under
  `.cache/results` by SHA-256 content hash, with image-URL aliases in memory.
  The disk namespace includes the OCR and translation configuration so changing
  providers or models does not reuse an incompatible result.

Submitting the same artwork again restores its PNG directly without repeating
OCR, translation, cleanup, or typesetting. Restart the backend after changing
any performance setting.

## Deterministic job completion

Extension and backend version `0.2.0` use job protocol `2`. The extension polls
the authoritative job snapshot immediately and every 750 milliseconds; each
request is aborted after three seconds. Five consecutive request failures become
an explicit backend-unreachable error. A cache hit may therefore be `completed`
on the very first poll. Only the newest job for an image is allowed to update its
overlay, and polling is cancelled when that image disappears.

Every snapshot includes `message`, `progress`, `revision`, and `updated_at`.
Backend work has a 600-second watchdog, so a hung provider becomes a `failed`
snapshot rather than a permanent percentage. The backend attaches the result
and PNG before publishing `completed`; diagnostic formatting and log writes run
afterward outside the API event loop.

After updating, restart the backend, reload the unpacked extension, and fully
refresh open Pixiv tabs. The popup shows the installed extension and protocol
versions; a mismatch reports those same restart/reload instructions.

### 3. Run the backend test

```powershell
$env:PYTHONPATH = "backend/src"
python -m unittest discover backend/tests -v
```

Run the build-free extension tests with Node.js:

```powershell
node extension/test/job-watcher.test.js
node extension/test/raster-loader.test.js
node extension/test/text-fit.test.js
```

## Translation diagnostics

Every completed real or mock job records cache status and millisecond timings for
cache lookup, image download, image decoding, OCR model loading, detection,
recognition, OCR overhead, Manga OCR model loading/inference,
translation, Ollama model loading/prompt evaluation/generation, and the complete
backend pipeline. Raster jobs additionally time bubble detection, mask creation,
cleanup, typesetting, and PNG encoding. Diagnostics also expose the resized detector dimensions and
number of recognition crops, Manga OCR selected/refined/fallback counts, and the
recognition provider used for each final block. The completed result retains each
exact Paddle source segment, final recognized source string, confidence,
orientation, paired translation, detected bubble box, cleanup mode, mask size,
and fitted font size.

Tiny, isolated, low-confidence non-Japanese boxes are discarded after OCR
refinement so detector noise is not translated into visible cleanup patches.

Rotating structured logs are written under `.cache/logs/backend.log`. They record
job ID, snapshot revision, stage transitions, cache status, terminal outcome,
exceptions, and post-completion diagnostics without storing image bytes. The
same recognition data is available in Chrome DevTools: open the Pixiv page's
**Console** and expand the `[Pixiv AutoTranslate]` groups to see timing and
OCR/translation tables. Use the source-versus-translation table to determine
whether a bad result began in OCR or translation.

## Safety and scope

The scaffold processes images in memory and binds the development server to the
loopback interface. Keep it local unless authentication, request limits, and a
production deployment model are added. Use the extension only for content you
are permitted to access and respect Pixiv's terms, creator rights, and reasonable
request rates.
