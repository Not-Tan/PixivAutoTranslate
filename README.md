# Pixiv AutoTranslate

An end-to-end skeleton for the in-browser manga translation system described in
`Pixiv Image Translation Program.pdf`.

The repository uses replaceable AI stages. It starts in a zero-download mock mode,
and includes opt-in PaddleOCR detection/recognition plus contextual translation
through a local Ollama server.

## What is included

- `extension/`: a build-free Manifest V3 extension for Pixiv.
- `backend/`: a local FastAPI service with job progress over Server-Sent Events.
- `docs/architecture.md`: component boundaries and the real-model integration
  points.

The extension observes dynamically inserted Pixiv images, asks its service worker
to retrieve the image, submits the bytes to the local API, and renders normalized
translation regions as non-destructive DOM overlays. The API runs a configurable
staged pipeline matching the report: detection, reading-order analysis, OCR, contextual
translation, an inpainting hook, and client-render preparation.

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

The backend prewarms both PaddleOCR modules and Ollama during application
startup, so `Application startup complete` now appears after the warmup attempt.
`GET /health` reports each provider as `ready` or includes its prewarm error.
Warmup failures are non-fatal so configuration problems can still be inspected.

## Performance behavior

- Large artwork is resized so its longest detection side is 1920 pixels by
  default. Detected coordinates stay normalized against the full image.
- Recognition receives only padded text-region crops from the original image;
  vertical crops are rotated for the recognizer and processed in batches of 8.
- Ollama translation and preload requests use `keep_alive: "30m"`, avoiding the
  normal five-minute inactive unload during a reading session.
- One expensive image pipeline runs at a time. Additional auto-translate jobs
  remain queued instead of competing for CPU and memory.
- Completed results are cached under `.cache/results` by SHA-256 content hash,
  with image-URL aliases in memory. The disk namespace includes the OCR and
  translation configuration so changing providers or models does not reuse an
  incompatible result.

Submitting the same artwork again returns the cached overlay without repeating
OCR or translation. Restart the backend after changing any performance setting.

### 3. Run the backend test

```powershell
$env:PYTHONPATH = "backend/src"
python -m unittest discover backend/tests -v
```

## Translation diagnostics

Every completed real or mock job records cache status and millisecond timings for
cache lookup, image download, image decoding, OCR model loading, detection,
recognition, OCR overhead,
translation, Ollama model loading/prompt evaluation/generation, and the complete
backend pipeline. Diagnostics also expose the resized detector dimensions and
number of recognition crops. The completed result retains each exact OCR source
string, confidence, orientation, and its paired translation.

The backend prints `PIXIV_AT_OCR` as soon as recognition finishes, so source text
survives even when translation fails, followed by one `PIXIV_AT_DIAGNOSTICS` JSON
object per completed job. The same data is available in Chrome DevTools: open the
Pixiv page's **Console** and expand the `[Pixiv AutoTranslate]` groups to see timing
and OCR/translation tables. Use the source-versus-translation table to determine
whether a bad result began in OCR or translation.

## Safety and scope

The scaffold processes images in memory and binds the development server to the
loopback interface. Keep it local unless authentication, request limits, and a
production deployment model are added. Use the extension only for content you
are permitted to access and respect Pixiv's terms, creator rights, and reasonable
request rates.
