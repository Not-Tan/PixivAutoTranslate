# Pixiv AutoTranslate

An end-to-end local implementation of the in-browser manga translation system described in
`Pixiv Image Translation Program.pdf`.

The repository uses replaceable AI stages. It starts in a zero-download mock mode,
and includes opt-in PaddleOCR detection/recognition plus contextual translation
through a local Ollama server.

## Original-resolution OCR and recovery (0.5.1)

- For Pixiv `img-master` previews, the extension asks Pixiv's artwork-page
  metadata for the exact original URL (including the correct file extension).
  Page metadata is shared across concurrent requests and cached briefly.
  If metadata or the original is unavailable, times out, is not an image, or
  exceeds 25 MiB, translation falls back to the displayed preview. Metadata
  lookup is bounded to 3 seconds and the original image download to 8 seconds.
- Detection still uses a reduced image, capped by
  `PIXIV_AT_OCR_DETECTION_MAX_SIDE` (1920 by default). Paddle recognition and
  Manga OCR use crops from the submitted full-resolution image. Original
  downloads can increase transfer time and memory use; the model is unchanged.
- Orientation and crop rotation now use actual pixel dimensions, including on
  portrait and landscape pages. Region coordinates remain normalized for display.
- Credible blank Paddle detections can use the existing Manga OCR budget of at
  most four blocks per page. Recovery requires strong detector evidence,
  Japanese output and plausible text length; failed recovery never creates a
  cleanup patch. Readable neighbouring columns survive failed recovery.
  Confident single Japanese characters are retained, while weak fragments need
  matching nearby vertical text; isolated Latin/digit/punctuation noise is rejected.
- Corrections reuse the completed job's actual source URL, even if the browser
  still displays a resized preview. OCR, pre-render and rendered cache revisions
  bypass old results; no manual cache deletion is necessary. Old corrections
  are not migrated to the new OCR layout.

Restart the backend, reload extension **0.5.1**, and fully refresh Pixiv tabs.
Protocol 3 is unchanged. No models need downloading.

## Region review and reusable stages (0.5.0)

After translating an image, click **Inspect text** at its upper-right corner.
Select a region in the panel or click one of the highlighted boxes on the image.
The panel shows recognized Japanese, the OCR provider/confidence, and English.
OCR confidence measures recognition confidence, not translation accuracy.

- **Save English** applies your wording and re-renders the image without running
  OCR or translation again.
- **Correct OCR & translate** saves the Japanese correction and translates only
  that region. The original OCR remains visible in the inspector.
- **Retry translation** retries the selected region using its saved Japanese.

If a model cannot translate a region after bounded repair, that region keeps its
original Japanese and the other translations still display. A warning tells you
how many regions need review. Provider errors before any translation is received
still produce a clear job error. A review session expires with its backend job;
use **Translate visible artwork** to reopen the cached image if that happens.
Corrections from an outdated result are rejected rather than overwriting newer
edits. Only the exact original image bytes can be submitted with a correction.

OCR extraction and pre-render page translations are cached independently under
`backend/.cache/results/stages` (or `stages` in your configured result-cache
directory). This JSON-only cache is capped at 128 MiB and removes least recently
used entries. A model/glossary change can reuse detection and recognition; a
rendering change can reuse both OCR and translations. Refinement/grouping may
run again when their configuration changes. Corrections survive restarts and
refreshes within the same OCR/translation configuration; they are cached data,
not a permanent export, and clearing/evicting the relevant caches removes them.
Diagnostics expose `ocr_cache_hit` and `translation_cache_hit` separately.

After updating: restart the backend, reload the unpacked extension (0.5.1), and
refresh open Pixiv tabs. Protocol 3 remains compatible with existing clients.

## What is included

- `extension/`: a build-free Manifest V3 extension for Pixiv.
- `backend/`: a local FastAPI service with protocol-v3 job snapshots and a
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

### Windows automatic startup (existing installation)

Once the root `.venv` and `backend/.env` are configured, run this once from
the project folder in PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-autostart.ps1
```

This installs **Pixiv AutoTranslate Backend** in Windows Task Scheduler for your
current account and starts it immediately. It runs without a terminal window,
15 seconds after sign-in, including on battery power. No administrator account
or stored password is required. Failed processes retry after one minute (up to
999 retries); duplicate launches are suppressed. Close any manually started
backend first so port 8000 is available.

The launcher uses the root `.venv`, loads `backend/.env`, and keeps the server
on `127.0.0.1:8000`. It waits for Ollama at login and starts a local Ollama server
if needed. Model warmup can take several minutes and consumes memory while the
backend is running. This setup starts at sign-in, not before anyone logs in.

```powershell
# Show task state, health, and recent startup errors:
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\autostart-status.ps1
# Stop the task and remove automatic startup:
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\remove-autostart.ps1
```

Startup/output logs rotate under `backend/.cache/logs/startup.log` (5 MB each,
three backups); regular job logs remain in their configured directory.
Per-request HTTP access lines are not logged, because the extension's status
polling would otherwise fill the startup log within days. To
restart after code or `.env` changes, use Task Scheduler to **End** then **Run**
the task. If the project folder moves, remove the old task first and reinstall
from the new location. The removal script retains your models and cache.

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
demo region. With auto-translate on, **Translate ahead** (two pages by default)
prepares the next pages of the work while you read the current one.

For a long work, **Translate all pages** prepares every page in one action. The
button names the page count, and an on-page chip reports progress and stops the
run. It needs no settings and works with auto-translate off, so you can prepare
a whole work now and read it later.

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
PIXIV_AT_OCR_RECOGNITION_MODEL=PP-OCRv5_server_rec
PIXIV_AT_TRANSLATOR_PROVIDER=ollama
PIXIV_AT_OLLAMA_MODEL=translategemma:12b-it-q4_K_M
PIXIV_AT_OLLAMA_KEEP_ALIVE=30m
PIXIV_AT_RESULT_CACHE_DIR=.cache/results
PIXIV_AT_JOB_TIMEOUT_SECONDS=600
PIXIV_AT_LOG_DIR=.cache/logs
```

Install Ollama and pull TranslateGemma, the sole translation model:

```powershell
ollama pull translategemma:12b-it-q4_K_M
```

Then start Ollama and the backend:

```powershell
uvicorn pixiv_translate.app:app --app-dir src --reload --env-file .env
```

The first PaddleOCR-enabled backend startup downloads the lightweight PP-OCRv5
detector and the more accurate `PP-OCRv5_server_rec` Japanese recognizer into
the ignored `.models` directory. Later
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
PIXIV_AT_MANGA_OCR_MAX_BLOCKS_PER_PAGE=4
```

After PaddleOCR lines are merged, Manga OCR re-recognizes only blocks below
`0.55` confidence, below `0.75` Japanese-character density, containing even one
ASCII letter/digit inside Japanese text, or containing a one-edit near-match to a
configured katakana glossary term. Up to four suspicious blocks are checked per
page; clean vertical text alone does not trigger the specialist model. Manga OCR receives the
complete original-resolution block crop without rotation, preserving multi-line
and vertical context. Manga OCR output must contain multiple Japanese characters
and have enough Japanese density. If Paddle found no Japanese, its original
detection/recognition confidence must also be credible before Manga OCR may
replace it. Missing models, weak evidence, inference errors, or suspicious output
fall back to the Paddle text without failing the job. A high-confidence Japanese
Paddle result is retained when the two recognizers substantially disagree,
preventing the specialist pass from regressing clean printed text.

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

The renderer cleans each original OCR column separately, even when several
columns were translated as one contextual paragraph. Uniform bubble and panel
interiors use a matched solid cover; gently varying backgrounds use a fitted
per-channel gradient; safe outlined-glyph masks use bounded OpenCV Telea
inpainting in an isolated subprocess; and uncertain texture falls back to the
best locally matched opaque patch. Patches extend just past the glyphs and
feather over 4–8 pixels, while their interior remains fully opaque so Japanese
cannot show beneath the English. All source regions are cleaned before any
English is drawn.

Free-floating English is anchored near the original image edge and capped at
5.5% of image width or about 1.15 times the detected Japanese glyph scale. Text
color follows reconstructed luminance and receives a restrained contrasting
outline only when needed.

### Single quality translation and terminology glossary

Every job uses the 8.1 GB `translategemma:12b-it-q4_K_M` model with TranslateGemma's single-user
Japanese-to-English prompt and numbered region markers. The prompt explicitly
preserves every clause, intention, name, honorific, sound effect, and tone
without summarizing. Output must contain each exact marker once, be nonempty and
English-only, and meet a conservative source/output completeness check. That
check ignores elongation marks and repeated sound units, so `ドドドドドド` may
become a single English word. Full-width Latin output such as `ＯＫ` is
normalized to ASCII before validation and typesetting.
Deficient regions receive one batch repair, then one isolated attempt per
unresolved region. Valid translations are retained. Regions still missing valid
English keep their original Japanese and report a reviewable error.

Every prompt starts with the same fixed instructions (about 90 tokens), and
reading them used to take 7–9 seconds per page on CPU. Gemma's sliding-window
cache can resume only from a snapshot taken four tokens before the end of an
earlier prompt, which pages never share. Before each page, the backend
therefore sends a one-token raw request that stops at the instructions, which
leaves a snapshot every page prompt can reuse. That costs about half a second
and cuts prompt reading to 1–2 seconds for a typical page. Everything
page-specific (retry notes, glossary terms, the text) follows the instructions,
and priming is skipped for models whose chat template is not Gemma's.

`backend/glossary.json` is the editable Japanese-to-English terminology source.
Only terms relevant to the current page are added to the prompt. Exact terms and
one-character katakana OCR near-matches must use the configured English spelling;
near-matches are deterministically normalized for the translation prompt while
the original OCR string remains available in diagnostics. Otherwise that region
is retried. A near-match must be a whole katakana word, so `ライバル` never
matches `スバル`. Three-kana terms accept a dropped kana or a look-alike swap:
`スル`, `スベル`, and `スパル` restore `スバル`, but `スキル` does not. Editing the glossary changes its digest and
automatically bypasses results cached with the previous terminology.

The 12B model is the strongest practical local TranslateGemma option for a 16 GB
machine, but it needs substantially more memory and time than 4B. Close unused
browser tabs or other memory-heavy programs if Windows begins paging.

The earlier Qwen Fast model is no longer used and may be removed:

```powershell
ollama rm qwen2.5:1.5b-instruct-q4_K_M
```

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
- If an image produces at most twelve detections, two selective overlapping
  left/right tile passes run at a 1600-pixel longest side. Results from all
  passes are mapped back to the full image and deduplicated before recognition,
  improving outlined manga text without multiplying detector work on normal
  pages.
- Recognition receives only padded text-region crops from the original image;
  vertical crops are rotated for the recognizer and processed in batches of 8.
- Ollama translation and preload requests use `keep_alive: "30m"`, avoiding the
  normal five-minute inactive unload during a reading session.
- One expensive image pipeline runs at a time. Additional auto-translate jobs
  remain queued instead of competing for CPU and memory, and report how many
  earlier pages they are waiting for. Already translated pages skip the queue.
- With auto-translate on, the extension submits the next pages of the work
  (`_pN_` in the image URL, up to the **Translate ahead** setting) once every
  page on screen has finished. They are queued with `priority=prefetch`, so any
  page on screen runs before them; only a prefetched page that is already
  processing can make it wait. Reaching a prepared page is a cache hit. The
  extension stops at the work's last page (a 404 from the image CDN) and cancels
  queued pages when you leave the work.
- **Translate all pages** covers a whole work, starting at the page on screen
  and wrapping to the start. It keeps three pages submitted at a time rather
  than queueing them all, so a long work does not flood the image CDN or hold
  every page's bytes in backend memory at once. Its pages also use
  `priority=prefetch`, so scrolling to an untranslated page still preempts them.
  The page count comes from the artwork page itself, falling back to Pixiv's
  page listing and then to stopping at the first 404. Stopping a run drops the
  pages still queued; the page already being processed finishes into the cache.
- Finished jobs are forgotten after 900 seconds without a poll, and never more
  than 64 are kept, so translating a hundred pages does not retain a hundred
  rendered PNGs until the next restart. Queued and processing jobs are never
  dropped. `GET /health` reports the retained counts.
- Queued pages the browser no longer needs are dropped: the extension cancels
  them when their image leaves the page or the route changes, and the backend
  skips any queued job whose status nobody has requested for 180 seconds (a
  closed tab). A page that is already processing always finishes into the
  cache.
- Completed results and their rendered PNGs are cached together under
  `.cache/results` by SHA-256 content hash, with image-URL aliases in memory.
  The disk namespace includes the OCR and translation configuration so changing
  providers, models, or the capture algorithm does not reuse an incompatible
  result. At startup the backend deletes entries no version can read again:
  results from another pipeline revision or an older cache format, damaged
  files, and PNGs whose result is missing. Results cached under other settings
  are kept, because restoring those settings makes them valid again.
- The disk cache is capped at `PIXIV_AT_RESULT_CACHE_MAX_MB` (1024 by default;
  `0` removes the limit). Startup and every newly cached page delete the least
  recently used pages first until the cache fits.

Submitting the same artwork again restores its PNG directly without repeating
OCR, translation, cleanup, or typesetting. Restart the backend after changing
any performance setting.

## Deterministic job completion

Backend and extension `0.5.1` use job protocol `3`. The extension polls
the authoritative job snapshot immediately and every 750 milliseconds; each
request is aborted after three seconds. Five consecutive request failures become
an explicit backend-unreachable error. A cache hit may therefore be `completed`
on the very first poll. Only the newest job for an image is allowed to update its
overlay, and polling is cancelled when that image disappears or the Pixiv route
changes. Auto-translation waits briefly for Pixiv's reader layout to settle and
rejects artwork elements covered by a foreground reader image, preventing a
translated base-page image from appearing behind `#1`, `#2`, and later pages.

Every snapshot includes `message`, `progress`, `revision`, and `updated_at`.
Backend work has a 600-second watchdog, so a hung provider becomes a `failed`
snapshot rather than a permanent percentage. The watchdog starts when a page
begins processing, so time spent waiting in the queue never counts against it,
and a timed-out job is stopped so the next page can start. The backend attaches the result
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
node --test extension/test/*.test.js
```

## Translation diagnostics

Every completed real or mock job records cache status and millisecond timings for
cache lookup, image download, image decoding, OCR model loading, detection,
recognition, OCR overhead, Manga OCR model loading/inference,
translation model/digest, repair count, instruction priming time, prompt/output
token counts, generation throughput,
Ollama model loading/prompt evaluation/generation, and the complete
backend pipeline. Raster jobs additionally time bubble detection, mask creation,
cleanup, typesetting, and PNG encoding. Diagnostics also expose the resized
detector dimensions, number of detection passes, number of recognition crops,
Manga OCR selected/refined/fallback counts, and the recognition provider used
for each final block. The completed result retains each
exact Paddle source segment and segment bounding box, final recognized source
string, confidence, orientation, paired translation, detected bubble box,
adaptive cleanup mode (`solid_cover`, `gradient_cover`, `inpainted_cover`, or
`fallback_cover`), reconstruction confidence, covered pixel/segment counts, and
fitted font size.

Tiny or weakly supported OCR boxes are discarded after refinement so detector
noise and Manga OCR hallucinations are not translated into visible cleanup
patches. Vertical grouping also caps a block's union width, preventing a chain of
nearby columns from absorbing unrelated text across the image. Neighboring
columns also need matching HSV ink signatures, so black- and purple-outlined
dialogue remains in separate contextual blocks.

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
