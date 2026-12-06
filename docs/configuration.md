# Configuration

Everything you can change in Pixiv AutoTranslate, and the details behind the setup steps
in the [README](../README.md). For how the pipeline works inside, see
[architecture.md](architecture.md).

- [How settings work](#how-settings-work)
- [Settings reference](#settings-reference)
- [Translators: Ollama and Gemini](#translators)
- [OCR, cleanup and typesetting](#ocr-cleanup-and-typesetting)
- [Glossary](#glossary)
- [Performance and caching](#performance-and-caching)
- [Saving and exporting](#saving-and-exporting)
- [Automatic startup](#automatic-startup)
- [Logs and diagnostics](#logs-and-diagnostics)

## How settings work

The backend reads its settings from `backend/.env`. Create it from the example:

```powershell
Copy-Item backend\.env.example backend\.env
```

- `.env` is ignored by Git, so your settings and API key stay on your computer.
- The example starts in **mock mode**: no models are downloaded and every page gets a
  clearly labelled demo translation. The README's quick start switches on the real
  pipeline.
- Relative paths such as `.models` and `.cache/results` are relative to `backend/`.
- If a value is invalid, the backend refuses to start and the error names the setting.

**Apply a change by restarting the backend.** With automatic startup, open Windows
**Task Scheduler**, find **Pixiv AutoTranslate Backend**, choose **End**, then **Run**. If you
started it in a terminal, press Ctrl+C and run the start command again. Don't start a
second copy: only one backend can use port 8000.

## Settings reference

Defaults are the values the backend uses when a setting is missing.

### Server and limits

| Setting | Default | What it does |
|---|---|---|
| `PIXIV_AT_HOST`, `PIXIV_AT_PORT` | `127.0.0.1`, `8000` | Listed in `.env.example` for reference only; the backend doesn't read them. The address comes from the start command (`127.0.0.1:8000`), which the extension expects. |
| `PIXIV_AT_MAX_IMAGE_MB` | `25` | Largest image the backend accepts. |
| `PIXIV_AT_JOB_TIMEOUT_SECONDS` | `600` | Watchdog for one page. The clock starts when the page begins processing, not while it waits in the queue. |

### OCR

| Setting | Default | What it does |
|---|---|---|
| `PIXIV_AT_OCR_PROVIDER` | `mock` | `paddleocr` for real text detection and recognition, `mock` for a demo region. |
| `PIXIV_AT_OCR_DEVICE` | `cpu` | Device passed to PaddleOCR. |
| `PIXIV_AT_MODEL_CACHE_DIR` | `.models` | Where OCR models are downloaded. |
| `PIXIV_AT_OCR_DETECTION_MAX_SIDE` | `1920` | Longest side of the reduced image used for text detection (512–4096). Recognition still uses the full-resolution image. |
| `PIXIV_AT_OCR_RECOGNITION_BATCH_SIZE` | `8` | Text crops recognised per batch (1–64). |
| `PIXIV_AT_OCR_RECOGNITION_MODEL` | `PP-OCRv5_server_rec` | PaddleOCR recognition model. |
| `PIXIV_AT_MANGA_OCR_ENABLED` | `false` | Re-reads doubtful text blocks with Manga OCR. Needs `PIXIV_AT_OCR_PROVIDER=paddleocr`. |
| `PIXIV_AT_MANGA_OCR_MODEL` | `kha-white/manga-ocr-base` | Manga OCR model. |
| `PIXIV_AT_MANGA_OCR_FORCE_CPU` | `false` | Runs Manga OCR on the CPU. |
| `PIXIV_AT_MANGA_OCR_CONFIDENCE_THRESHOLD` | `0.78` | PaddleOCR confidence below which Manga OCR's reading can replace PaddleOCR's more easily (0–1). |
| `PIXIV_AT_MANGA_OCR_PADDING_RATIO` | `0.01` | Extra margin around each block crop (0–0.1). |
| `PIXIV_AT_MANGA_OCR_MAX_BLOCKS_PER_PAGE` | `4` | Most blocks Manga OCR checks per page (1–16). |

### Cleanup and typesetting

| Setting | Default | What it does |
|---|---|---|
| `PIXIV_AT_RASTER_RENDERING_ENABLED` | `false` | Erases the Japanese and letters the English into a new PNG. When off, translations are shown as text boxes over the image. |
| `PIXIV_AT_TYPESETTING_FONT_PATH` | *(empty)* | Font file for the English text, for example `C:\Windows\Fonts\arial.ttf`. |
| `PIXIV_AT_INPAINT_RADIUS` | `3` | Radius for inpainting outlined text (1–15). |

### Translation

| Setting | Default | What it does |
|---|---|---|
| `PIXIV_AT_TRANSLATOR_PROVIDER` | `mock` | `ollama` (local), `gemini` (cloud, text only) or `mock`. |
| `PIXIV_AT_TARGET_LANGUAGE` | `English` | Output language. Gemini supports English only; the prompts and checks are built for English. |
| `PIXIV_AT_GLOSSARY_PATH` | `backend/glossary.json` | Terminology file. Not in `.env.example`. Set it empty to turn the glossary off. |
| `PIXIV_AT_OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama server. |
| `PIXIV_AT_OLLAMA_MODEL` | `translategemma:12b-it-q4_K_M` | Ollama model. |
| `PIXIV_AT_OLLAMA_TIMEOUT_SECONDS` | `300` | Time limit for one Ollama request. |
| `PIXIV_AT_OLLAMA_PREWARM_ENABLED` | `false` | Loads the model when the backend starts, instead of on the first translation. |
| `PIXIV_AT_OLLAMA_KEEP_ALIVE` | `1m` | How long Ollama keeps the model in memory after the last request. |
| `GEMINI_API_KEY` | *(empty)* | Your Gemini API key. The backend doesn't read `GOOGLE_API_KEY`. |
| `PIXIV_AT_GEMINI_MODEL` | `gemini-3.8-flash` | Gemini model ID. |
| `PIXIV_AT_GEMINI_TIMEOUT_SECONDS` | `90` | Time limit for one Gemini request (1–180). |
| `PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS` | `12` | Minimum gap between Gemini requests, repairs included (0–300). |

### Cache and logs

| Setting | Default | What it does |
|---|---|---|
| `PIXIV_AT_RESULT_CACHE_DIR` | `.cache/results` | Saved translations and rendered PNGs. |
| `PIXIV_AT_RESULT_CACHE_MAX_MB` | `1024` | Disk cap for saved results; `0` removes the limit. The least recently used pages are deleted first. |
| `PIXIV_AT_LOG_DIR` | `.cache/logs` | Job logs (`backend.log`). |

## Translators

### Ollama (local)

Ollama runs the translation model on your computer, so nothing leaves it.

```powershell
winget install Ollama.Ollama
ollama pull translategemma:12b-it-q4_K_M
```

```dotenv
PIXIV_AT_TRANSLATOR_PROVIDER=ollama
PIXIV_AT_OLLAMA_MODEL=translategemma:12b-it-q4_K_M
PIXIV_AT_OLLAMA_PREWARM_ENABLED=false
PIXIV_AT_OLLAMA_KEEP_ALIVE=1m
```

- **Size and memory.** The Ollama app takes about 3.4 GB and the model 8.1 GB. TranslateGemma
  12B is the strongest practical local option for a 16 GB computer, but it needs much more
  memory and time than smaller models. Close unused browser tabs and other memory-heavy
  programs if Windows starts paging.
- **Loading.** The model isn't loaded when the backend starts. It loads on the first page
  that isn't already saved, and Ollama unloads it after one idle minute, never during
  active translation. The next new page pays the loading cost again; saved pages don't need
  the model. Auto-translate and **Translate ahead** count as real work and can keep the
  model busy, so turn them off if you only want manual translation. Set
  `PIXIV_AT_OLLAMA_PREWARM_ENABLED=true` to load it at startup instead.
- **Health check.** `GET /health` reports the translator as
  `on-demand (startup warmup disabled)`, with `ollama_prewarm_enabled` and
  `ollama_keep_alive`. These describe the settings, not whether the model is loaded right
  now; run `ollama ps` to see that.
- **Automatic startup** may start the lightweight Ollama server at sign-in. That doesn't load
  the model's weights.

### Gemini (cloud, text only)

Gemini is optional. Your Ollama setup keeps working until you change the provider in
`backend/.env`.

**Get a free-tier API key**

1. Open [Google AI Studio API keys](https://aistudio.google.com/apikey), sign in, and accept
   Google's terms if asked. New users may already have a default project and key; otherwise
   choose **Create API key** and select or create a project.
2. Use a project whose tier is **Free**. Don't enable billing, link a billing account or add
   prepaid credits for this trial. A paid project's key is charged at normal API rates: this
   app can't enforce free billing or detect your billing tier. Google AI Plus isn't required.
3. Put the key only in `backend/.env`, as shown below. Never paste it into a chat, the
   extension, source code or `.env.example`. Keys created in AI Studio are limited to the
   Generative Language API by default; if you use an older key, check that its restrictions
   allow that API.

See Google's [key setup guide](https://ai.google.dev/gemini-api/docs/api-key),
[billing guide](https://ai.google.dev/gemini-api/docs/billing) and
[pricing and data-use table](https://ai.google.dev/gemini-api/docs/pricing). The default
model, `gemini-3.8-flash`, was listed with free-tier text input and output when checked on
2026-10-16. Availability and quotas depend on your project and region.

**Configure the backend**

If you installed the backend before version 0.6.0, update its dependencies first:

```powershell
.\.venv\Scripts\python.exe -m pip install -e .\backend
```

Change only these settings in `backend/.env`. Replace the existing provider line rather
than adding a second one, and keep your OCR and cleanup settings:

```dotenv
PIXIV_AT_TRANSLATOR_PROVIDER=gemini
GEMINI_API_KEY=paste_your_key_here
PIXIV_AT_GEMINI_MODEL=gemini-3.8-flash
```

Optional limits, shown with their defaults:

```dotenv
PIXIV_AT_GEMINI_TIMEOUT_SECONDS=90
PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS=12
```

Restart the backend, then open `http://127.0.0.1:8000/health` and check for:

```json
{
  "translator_provider": "gemini",
  "translation_model": "gemini-3.8-flash",
  "translation_location": "cloud-text-only",
  "gemini_api_key_configured": true
}
```

`configured` means a key is present, **not** that Google has accepted it. The backend makes
no warm-up calls to Google. For the first test, turn **Auto-translate** and **Translate
ahead** off, open one image and click **Translate visible artwork**; that first translation
tests your key and quota. Wait with **Translate all pages** until you've checked your
[quota usage](https://aistudio.google.com/usage).

**Privacy, quality and limits**

- Only the recognised Japanese (or your corrected Japanese), region IDs, relevant glossary
  entries and translation instructions go to Google. Images, Pixiv URLs, browser cookies and
  page or account details are not sent. OCR, Manga OCR, cleanup and typesetting stay local.
  The API key travels as an authentication header, never in the prompt or a URL.
- Free-tier requests may be used to improve Google's products, so don't send sensitive
  material. Google's safety filters can block some content; the app shows a clear error
  and doesn't try to work around it.
- Each new page normally makes one request. At most one more request repairs only the
  regions that came back deficient. Region IDs, readable English, glossary spellings and
  length are checked locally. These checks are safeguards, not proof that every
  translation is right.
- Requests start at least 12 seconds apart by default, repairs included, and only one image
  is processed at a time. That's local pacing, **not** a guarantee about Google's quota. A
  429 error stops the request and starts a shared cooldown; there are no automatic retries
  and no fallback to another model or provider. If the daily quota runs out, wait for the
  reset rather than clicking again. Raise the interval if your project's requests-per-minute
  limit is lower.
- Results are saved separately per provider, model, prompt revision and glossary. Existing
  OCR results are reused, so you never need to delete the cache. Changing the API key
  doesn't force retranslation. Google can change a model behind the same name, and there's
  no local way to detect that. When part of a page fails, those regions keep their Japanese
  and can be retried with **Inspect text**.
- Token counts and translation time appear in the diagnostics when Google returns them.
  Model-loading and per-token timings stay empty because Google doesn't report them.
- The automated tests use simulated Google responses: they spend no quota and don't check
  your key. Check real speed and quality yourself after setting it up.

**Switch back to Ollama** by setting `PIXIV_AT_TRANSLATOR_PROVIDER=ollama` and restarting
the backend. Keep your `PIXIV_AT_OLLAMA_MODEL` line. While Gemini is selected, automatic
startup doesn't start or wait for Ollama.

## OCR, cleanup and typesetting

The quick start installs all three optional extras: `local-ocr` (PaddleOCR), `manga-ocr`
and `cleanup`. They're optional because they download much more than mock mode.

### PaddleOCR

```dotenv
PIXIV_AT_OCR_PROVIDER=paddleocr
PIXIV_AT_MODEL_CACHE_DIR=.models
PIXIV_AT_OCR_DETECTION_MAX_SIDE=1920
PIXIV_AT_OCR_RECOGNITION_BATCH_SIZE=8
PIXIV_AT_OCR_RECOGNITION_MODEL=PP-OCRv5_server_rec
```

The first start with PaddleOCR downloads the PP-OCRv5 detector and the more accurate
`PP-OCRv5_server_rec` Japanese recogniser into `backend/.models`. After that, everything
runs locally. PaddleOCR (and Manga OCR, if enabled) loads when the backend starts; if loading
fails, the backend still starts so you can inspect `/health`. To test OCR before setting up a
translator, leave `PIXIV_AT_TRANSLATOR_PROVIDER=mock`.

### Manga OCR refinement

PaddleOCR stays the fast first pass. Manga OCR re-reads only the blocks that look doubtful,
at most four per page:

```dotenv
PIXIV_AT_MANGA_OCR_ENABLED=true
PIXIV_AT_MANGA_OCR_MODEL=kha-white/manga-ocr-base
PIXIV_AT_MANGA_OCR_FORCE_CPU=true
PIXIV_AT_MANGA_OCR_CONFIDENCE_THRESHOLD=0.78
PIXIV_AT_MANGA_OCR_PADDING_RATIO=0.01
PIXIV_AT_MANGA_OCR_MAX_BLOCKS_PER_PAGE=4
```

The first time it's enabled, it downloads a model of roughly 400 MB into
`backend/.models/huggingface`. It's loaded when the backend starts, and on the CPU it only
adds work for the blocks it checks. If the model is missing or its reading looks wrong, the
PaddleOCR text is kept and the page still completes. The exact selection rules are in
[architecture.md](architecture.md#manga-ocr-selection).

### Cleanup and typesetting

```dotenv
PIXIV_AT_RASTER_RENDERING_ENABLED=true
PIXIV_AT_TYPESETTING_FONT_PATH=C:\Windows\Fonts\arial.ttf
PIXIV_AT_INPAINT_RADIUS=3
```

With this on, the backend erases the Japanese, letters the English into a new PNG, and the
extension shows that PNG over the original Pixiv image, so **Show translations** switches
between them instantly. The PNG is served at `/v1/jobs/{id}/rendered`; downloading and
decoding it share a 10-second limit. If it can't be loaded, or rendering is off, the
extension shows the translations as text boxes over the image instead, with a small warning.
How the cleanup works is described in [architecture.md](architecture.md#cleanup-and-typesetting).

## Glossary

`backend/glossary.json` maps Japanese terms to the English spelling you want. It ships with
a few Re:Zero names as an example; replace them with the terms for the works you read.

- Only terms that appear on the current page are added to the prompt.
- A term must come out with your spelling; otherwise that region is retried.
- Katakana OCR slips are corrected before translation: a whole katakana word that's one
  character off from a glossary term is treated as that term. So `スル`, `スベル` and `スパル`
  become `スバル`, but `スキル` doesn't, and `ライバル` never matches `スバル`. The original OCR
  text stays in the diagnostics.
- Editing the glossary changes its fingerprint, so pages saved with the old terms are
  translated again the next time you open them.

## Performance and caching

- **Detection** runs on a copy resized so its longest side is 1920 pixels. If a page has 12
  or fewer detections, two overlapping left/right tile passes at 1600 pixels run as well,
  which helps with outlined manga text. **Recognition** reads padded crops from the
  full-resolution image.
- **One page at a time.** Only one expensive page runs at once. Others wait in a queue that
  reports how many pages are ahead; pages already saved skip the queue.
- **Translate ahead** (with auto-translate on, two pages by default) submits the next pages of
  a work once every page on screen is finished. They run at lower priority, so a page on
  screen always goes first. It stops at the work's last page and cancels queued pages when
  you leave the work.
- **Translate all pages** starts at the page on screen and wraps around to the start. It keeps
  three pages submitted at a time, so a long work doesn't flood Pixiv's image server or the
  backend's memory, and its pages also run at lower priority. The page count comes from the
  artwork page, then Pixiv's page list, then stopping at the first missing page. Stopping a
  run drops the queued pages; a page already processing finishes and is saved.
- **Abandoned work is dropped.** The extension cancels queued pages when their image leaves
  the screen or you navigate away, and the backend skips queued pages nobody has asked
  about for 180 seconds (for example, a closed tab). A page that is already processing
  always finishes and is saved.
- **Finished jobs** are forgotten after 900 seconds without a status check, and at most 64 are
  kept, so translating a hundred pages doesn't keep a hundred PNGs in memory. `GET /health`
  reports the counts.
- **Saved results** are stored in `.cache/results` and survive restarts. Opening a saved page
  shows it immediately: no download, OCR, model or rendering. At startup the backend removes
  only entries no version can use again (old pipeline revisions or formats, damaged files,
  orphaned PNGs). Results saved under other settings are kept, because switching back makes
  them valid again. The disk cap is `PIXIV_AT_RESULT_CACHE_MAX_MB`.
- **OCR and translation steps** are also saved separately in `.cache/results/stages` (JSON
  only, capped at 128 MiB), so changing the model or glossary can reuse OCR, and changing
  rendering can reuse both.

Restart the backend after changing any performance setting. You never need to delete the
cache: changed settings bypass old results automatically.

## Saving and exporting

The popup's **Save for your phone** section needs Chrome's **downloads** permission, which
the extension requests.

- **Save current page (PNG)** saves the translated page most visible in the reader. It
  identifies the page from the image itself, not from the `#1` part of the URL.
- **Download original work** saves Pixiv's untranslated original pages as separate files. It
  reads the work's page list from Pixiv, downloads and checks each original, and saves it
  through Chrome. Originals are never sent to the backend.
- **Export saved pages (ZIP)** bundles the work's saved translated PNGs in reading order,
  including pages prepared by Translate ahead or Translate all pages and pages saved before
  a backend restart. It does **not** translate missing pages; run **Translate all pages**
  first for a complete work.

**Where files go.** Translated pages and ZIPs go to `Downloads\Pixiv AutoTranslate`; original
pages go straight into `Downloads` (your Chrome download folder). Chrome may ask where to
save if it's set up that way. Press **Ctrl+J** to check progress and open the folder.
Repeated exports get new names instead of overwriting, for example
`pixiv-137104895-p001-translated.png` and `pixiv-137104895-translated.zip`. Page numbers in
file names start at 1.

**What a ZIP contains.** A `README.txt` lists missing pages and pages with failed regions; if
the page count is unknown, it says the ZIP may be incomplete. Only PNGs saved under the
current backend settings are included. Text-box-only results, outdated cache entries and
missing or damaged PNGs can't be exported. If a page was saved several times, the newest
render is used, including your corrections. Exporting never runs OCR, Ollama or Gemini, and
the PNGs are copied byte for byte, so no quality is lost.

**Limits.** Exports are independent copies, so clearing the cache or unloading Ollama
doesn't affect downloaded files. ZIPs are built on disk with a small buffer, not in memory.
One export holds at most 1000 pages or 512 MiB of PNGs; save pages individually for larger
works. If a saved page changes or is removed while a ZIP is being built, the ZIP is
discarded; just try again.

**Export API.** `GET /v1/exports/{work_id}` lists saved pages.
`GET /v1/exports/{work_id}/download?page_index=0` downloads one PNG (`page_index` starts at
0), and the same URL without `page_index` downloads the ZIP. Adding `expected_pages=N` adds
completeness information; it doesn't request translation.

## Automatic startup

`scripts\install-autostart.ps1` (run once from the project folder) adds **Pixiv AutoTranslate
Backend** to Windows Task Scheduler for your account and starts it immediately.

- It runs without a terminal window, 15 seconds after you sign in, also on battery. It needs
  no administrator account or stored password. It starts at sign-in, not before anyone logs
  in.
- If the backend fails, it retries after one minute (up to 999 times). Duplicate launches
  are suppressed. Close any backend you started by hand first, so port 8000 is free.
- The launcher (`scripts/background_backend.py`) uses the root `.venv`, loads
  `backend/.env` and serves on `127.0.0.1:8000`. With Ollama selected, it waits for Ollama
  at sign-in and starts the Ollama server if needed; with Gemini it skips that.
- Startup output goes to `backend/.cache/logs/startup.log` (5 MB per file, three backups).
  Individual HTTP requests aren't logged, because the extension's status checks would fill
  the log within days.
- To restart after changing code or `.env`, **End** then **Run** the task in Task Scheduler.
- If you move the project folder, remove the task first and install it again from the new
  location. Removing the task keeps your models and cache.

```powershell
# Show task state, health and recent startup errors
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\autostart-status.ps1
# Stop the task and remove automatic startup
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\remove-autostart.ps1
```

## Logs and diagnostics

- **Backend log:** `backend/.cache/logs/backend.log` (rotating). It records each job's ID,
  stages, cache status, outcome, errors and diagnostics, but never image data.
- **Browser console:** on a Pixiv page, open Chrome DevTools → **Console** and expand the
  `[Pixiv AutoTranslate]` groups. They show timings and side-by-side OCR and translation
  tables, so you can tell whether a bad line started as an OCR mistake or a translation
  mistake.
- **Health:** `http://127.0.0.1:8000/health` shows the version, providers, models, glossary
  and warm-up status.

The full list of diagnostic fields is in [architecture.md](architecture.md#diagnostics).
