# Pixiv AutoTranslate

An in-browser manga translation system with local OCR, cleanup, and typesetting, described in
`Pixiv Image Translation Program.pdf`.

The repository uses replaceable AI stages. It starts in a zero-download mock mode,
and includes opt-in PaddleOCR detection/recognition plus contextual translation
through a local Ollama server or opt-in, text-only Gemini API translation.

## Save translated or original images for your phone (0.7.3)

Reload the unpacked extension at `chrome://extensions` and fully refresh open
Pixiv tabs. Chrome's **downloads** permission is required. Protocol 3,
translation settings, and existing cache keys are unchanged.

Open the extension popup on a Pixiv artwork and use **Save for your phone**:

- **Save current page (PNG)** saves the artwork page most visible in the reader.
  It uses the page's actual image identity, not the URL's `#1` fragment.
- **Download original work** downloads Pixiv's untranslated original page images
  as individual files directly in `Downloads`, named with the work ID, page
  number, and `original` suffix. It reads the work's Pixiv page list, fetches
  and validates each original from Pixiv, then saves it through Chrome. The
  images are not sent to the translation backend.
- **Export saved pages (ZIP)** exports the current work's cached PNGs in reading
  order, including completed translate-ahead/all-pages results and pages saved
  before a backend restart. It does **not** translate missing pages. Use
  **Translate all pages** first if you want to prepare a complete work.

Translated page and ZIP exports go into `Downloads/Pixiv AutoTranslate`; original
pages go directly in `Downloads` (under your configured Chrome download folder).
Chrome may ask where to save if your browser is configured to do so. Press
**Ctrl+J** to check completion and open the containing folder. Repeated exports
get unique filenames instead of overwriting existing files.
Examples: `pixiv-137104895-p001-translated.png` and
`pixiv-137104895-translated.zip`. Page numbers in filenames start at 1.

The ZIP includes a `README.txt` identifying missing pages and pages with failed
translation regions; unknown page counts are explicitly marked as potentially
incomplete. Only the current backend configuration's saved raster output is
included. DOM-only overlays, obsolete cache revisions, and missing/corrupt PNGs
cannot be exported. If several saved variants exist for a page, the latest saved
render is used, including manual corrections. Exports do not run OCR, load
Ollama, or call Gemini. The PNG bytes are copied unchanged, preserving quality.

Exports are independent copies: cache cleanup or unloading Ollama cannot erase
downloaded files. ZIP construction uses temporary disk storage and a small copy
buffer, not a whole-work RAM allocation. An export is limited to 1000 pages or
512 MiB of PNGs; save individual pages for larger works. If a cache entry changes
or is evicted while preparing an export, retry; failed archives are discarded.

### Send to iPhone using LocalSend

1. Install [LocalSend](https://localsend.org/) on Windows and your iPhone.
2. Connect both devices to the same trusted local Wi-Fi and open LocalSend on both.
   Allow local-network access on iPhone and private-network firewall access on
   Windows if prompted.
3. In Windows LocalSend, choose **Send**, select your exported PNG or ZIP, and
   select your iPhone. Accept the transfer on your iPhone.
4. Open the received PNGs, or extract the ZIP in the iPhone's Files app.

LocalSend performs the local transfer; the extension does not install it, send
files automatically, upload artwork to a cloud service, or expose the backend
to your Wi-Fi network. The PC and Ollama are not needed to view received files.

Export API: `GET /v1/exports/{work_id}` lists saved pages;
`GET /v1/exports/{work_id}/download?page_index=0` downloads one PNG (zero-based),
and the same download URL without `page_index` downloads the ZIP. Optional
`expected_pages=N` adds completeness information; it does not request translation.

## Try Gemini API translation (0.6.0)

Gemini is optional. The existing Ollama configuration keeps working until you
explicitly change the provider in `backend/.env`. Your current `.env` is not
overwritten by this update. Protocol 3 is unchanged.

### Get a free-tier API key

1. Open [Google AI Studio API keys](https://aistudio.google.com/apikey), sign in,
   and accept Google's terms if prompted. New users may already have a default
   project/key; otherwise choose **Create API key** and select/create a project.
2. Use a project whose tier is **Free**. Do **not** enable billing, link a billing
   account, or add prepaid credits for this trial. An existing paid project/key
   incurs its normal API charges: this app cannot enforce free billing or detect
   your billing tier. Google AI Plus is not required.
3. Copy the key privately into `backend/.env` as below. Never paste it into a chat,
   the extension, source code, or `.env.example`. `.env` is ignored by Git. Keys
   created in AI Studio are restricted to the Generative Language API by default.
   If using an older key, confirm its restrictions permit that API.

See Google's [key setup guide](https://ai.google.dev/gemini-api/docs/api-key),
[billing guide](https://ai.google.dev/gemini-api/docs/billing), and
[current pricing/data-use table](https://ai.google.dev/gemini-api/docs/pricing).
The default is `gemini-3.8-flash`, listed with free-tier text input/output when
checked on 2026-10-16. Availability and quotas depend on your project and region.

### Configure the installed app

From the project root in PowerShell, update the backend's lightweight HTTP dependency:

```powershell
& .\.venv\Scripts\python.exe -m pip install -e .\backend
```

Edit **only these settings** in your existing `backend/.env` (replace an existing
provider line rather than creating duplicate lines; keep OCR/cleanup settings):

```dotenv
PIXIV_AT_TRANSLATOR_PROVIDER=gemini
GEMINI_API_KEY=paste_your_key_here
PIXIV_AT_GEMINI_MODEL=gemini-3.8-flash
```

Optional limits, with these defaults:

```dotenv
PIXIV_AT_GEMINI_TIMEOUT_SECONDS=90
PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS=12
```

The key setting is `GEMINI_API_KEY`; this app does not read `GOOGLE_API_KEY`.
Restart the backend to apply changes. With automatic startup, open Windows
**Task Scheduler**, find **Pixiv AutoTranslate Backend**, choose **End**, then
**Run**. If you start it manually, stop the existing terminal process with
Ctrl+C and rerun your usual command with `--env-file .env` from `backend/`.
Do not start a second copy on port 8000.

Reload the extension at `chrome://extensions` (version **0.6.0**) and fully
refresh Pixiv tabs. Visit `http://127.0.0.1:8000/health` and confirm:

```json
{
  "translator_provider": "gemini",
  "translation_model": "gemini-3.8-flash",
  "translation_location": "cloud-text-only",
  "gemini_api_key_configured": true
}
```

`configured` means a key is present, **not** that Google has validated it. No
cloud warmup calls are made. First turn **Auto-translate** off and **Translate
ahead** off, open one image, then click **Translate visible artwork**. This makes
the first real translation the key/quota test. Leave **Translate all pages** for
later once you have checked your [active quota](https://aistudio.google.com/usage).

### Privacy, quality, and limits

- Only recognized Japanese (or Japanese you correct), region IDs, relevant
  glossary entries, and translation instructions go to Google. Images, Pixiv URLs,
  browser cookies, and page/account metadata are not sent. OCR, Manga OCR,
  background reconstruction, and typesetting stay local. Google receives the API
  key as an authentication header, never as prompt text or a URL parameter.
- Free-tier submissions may be used to improve Google's products. Do not send
  sensitive material. Cloud safety restrictions can block some content; the app
  shows a clear error without trying to bypass them.
- Each uncached page normally makes one structured request. A maximum of one
  additional request repairs only deficient regions. Exact integer IDs, readable
  English, the glossary, and conservative length checks are validated locally.
  These are safeguards, not proof that every translation is correct.
- Requests start at least 12 seconds apart by default (including repairs), and
  only one image is processed at a time. This is local pacing, **not** Google's
  quota guarantee. A 429 error stops the request and starts a shared cooldown;
  there are no automatic HTTP retries or paid/model/provider fallbacks. Daily
  quota exhaustion needs a reset, not repeated clicks. Increase the interval if
  your project's requests-per-minute limit is lower. HTTP timeouts are bounded.
- Completed results are cached separately by provider, model, prompt revision,
  and glossary. Existing OCR extraction can be reused. No cache deletion is
  needed. A changed API key does not force retranslation. A remote model name can
  change server-side; there is no local weight digest. Failed regions of a partial
  page retain Japanese and can be retried with **Inspect text**.
- Token counts and translation duration appear in diagnostics when returned by
  Google. Local model-load/eval times and inference token speed are left empty
  because Google does not report those timings.
- To return to local translation, set `PIXIV_AT_TRANSLATOR_PROVIDER=ollama` and
  restart the backend. Keep your existing `PIXIV_AT_OLLAMA_MODEL` setting. The
  automatic launcher does not start/wait for Ollama while Gemini is selected.

The integration tests use simulated Google responses; they do not spend quota
or validate your account/key. Real latency and translation quality must be checked
after you configure the key.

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

Restart the backend, reload extension **0.6.0**, and fully refresh Pixiv tabs.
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

After updating: restart the backend, reload the unpacked extension (0.6.0), and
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
on `127.0.0.1:8000`. With the Ollama provider it waits for Ollama at login and
starts a local Ollama server if needed; Gemini skips that step. Local model
warmup can take several minutes and consumes memory while the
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
PIXIV_AT_OLLAMA_PREWARM_ENABLED=false
PIXIV_AT_OLLAMA_KEEP_ALIVE=1m
PIXIV_AT_RESULT_CACHE_DIR=.cache/results
PIXIV_AT_JOB_TIMEOUT_SECONDS=600
PIXIV_AT_LOG_DIR=.cache/logs
```

For local translation, install Ollama and pull TranslateGemma:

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

The backend prewarms the configured PaddleOCR modules and optional Manga OCR
refiner during application startup. Ollama model warmup is disabled by default:
TranslateGemma loads on the first uncached translation, not when the backend
starts. `GET /health` reports the translator as `on-demand (startup warmup disabled)`,
along with `ollama_prewarm_enabled: false` and `ollama_keep_alive: "1m"`.
These describe the configured policy, not whether a model is currently loaded;
use `ollama ps` to check loaded models. Other providers report their own startup
status, and OCR warmup failures remain non-fatal so configuration can be inspected.

For local translation, the automatic launcher may still start the lightweight
Ollama server. This does not load TranslateGemma's weights. After changing an
existing `backend/.env`, restart the backend once for the new policy to apply.
If using auto-start, end and run the **Pixiv AutoTranslate Backend** task in
Windows Task Scheduler; otherwise restart the backend terminal command.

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
- Ollama uses the same 12B TranslateGemma model, loaded only when translation is
  needed. All inference requests (including prompt priming and repairs) use
  `keep_alive: "1m"`: Ollama unloads the model after one minute idle, not during
  active translation. The next uncached page then pays the model-loading cost.
  Peak memory during translation is unchanged; this reduces idle memory use.
  Cache hits and already displayed translations do not need model inference and
  survive unloading. Auto-translate and translate-ahead jobs are real work and
  can keep the model busy; turn off those options if you want strictly manual use.
  `PIXIV_AT_OLLAMA_PREWARM_ENABLED=true` explicitly opts back into startup warmup.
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
  `.cache/results` by SHA-256 content hash. In 0.7.1, the extension first sends
  the displayed image URL and dimensions to `POST /v1/jobs/cache`, before
  fetching Pixiv page metadata or downloading the original/preview image.
  The backend rebuilds a small source index from existing cache files after a
  restart. A matching saved result becomes an immediately completed job with
  its PNG: no source download, OCR, model inference, or rendering is needed.
  Full-page preview/original sizes can share a result when artwork ID, page,
  image revision, aspect ratio, and translation settings match. Transformed
  or cropped CDN paths require an exact path match; uncertain images use the
  existing download-and-content-hash route. Manual corrections are preferred
  over unedited variants, and retain their exact original source for further edits.
  Lookup is bounded to two seconds on the backend and three seconds in the
  extension. A miss or unavailable lookup falls back to normal submission.
  Model digest checks use metadata only and do not load Ollama. The one-minute
  idle-unload policy is unchanged. Cache-hit timings describe this retrieval,
  not historical OCR/translation time from the original job.
  The disk namespace includes the OCR and translation configuration so changing
  providers, models, or the capture algorithm does not reuse an incompatible
  result. At startup the backend deletes entries no version can read again:
  results from another pipeline revision or an older cache format, damaged
  files, and PNGs whose result is missing. Results cached under other settings
  are kept, because restoring those settings makes them valid again.
- The disk cache is capped at `PIXIV_AT_RESULT_CACHE_MAX_MB` (1024 by default;
  `0` removes the limit). Startup and every newly cached page delete the least
  recently used pages first until the cache fits.

Restart the backend, reload extension 0.7.3, and fully refresh open Pixiv tabs
to enable cache-first submission. Existing cache keys and protocol 3 are
unchanged; do not delete the cache.

Submitting the same artwork again restores its PNG directly without repeating
OCR, translation, cleanup, or typesetting. Restart the backend after changing
any performance setting.

## Deterministic job completion

Backend and extension `0.6.0` use job protocol `3`. The extension polls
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
