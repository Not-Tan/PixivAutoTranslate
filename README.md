# Pixiv AutoTranslate

A Chrome extension and local backend that translate Japanese manga on Pixiv into English
directly on the page. The original lettering is erased and the English is lettered into the
artwork.

<p align="center">
  <img src="docs/images/demo.gif" alt="A two-panel manga page on Pixiv, first with Japanese speech bubbles, then with the bubbles cleaned and lettered in English" width="480">
</p>
<p align="center"><sub>Demo artwork: fan art of Perugius (<i>Mushoku Tensei</i>) drawn by the author — <a href="https://www.pixiv.net/artworks/152925793">view on Pixiv</a></sub></p>

Text recognition (OCR), cleanup and lettering run on your computer. Translation runs either
locally through [Ollama](https://ollama.com) or, if you choose, through Google's Gemini API,
which receives only the recognised text.

> Pixiv AutoTranslate is an unofficial personal project. It isn't affiliated with or endorsed
> by pixiv Inc.

## Features

- **Translates in place.** Open an artwork and the translated page appears over the
  original. One switch flips back to the Japanese.
- **Clean results.** The Japanese is erased from each bubble and the English is fitted to
  the space.
- **Manga-aware OCR.** PaddleOCR reads vertical and horizontal text, and Manga OCR
  double-checks doubtful lines.
- **Your choice of translator.** TranslateGemma 12B runs locally through Ollama, or Gemini
  runs in the cloud on text only.
- **Fix mistakes yourself.** **Inspect text** shows the Japanese and English for every
  bubble, so you can correct either.
- **Whole works at once.** **Translate ahead** prepares the next pages while you read, and
  **Translate all pages** prepares a whole work for later.
- **Results are saved.** Opening a page you've already translated is instant, even after a
  restart.
- **Read on your phone.** Save single pages or a ZIP of a whole work, and send them to your
  phone with LocalSend.

<p align="center">
  <img src="docs/images/inspect-text.png" alt="The Inspect text panel next to a translated page, showing the recognised Japanese and the English translation for the selected speech bubble" width="760">
</p>
<p align="center"><sub><b>Inspect text</b> shows what was recognised and how it was translated, region by region.</sub></p>

## Requirements

- **Windows 10 or 11** and **Google Chrome**. The setup steps and scripts are written for
  Windows.
- **Python 3.11 or newer.**
- **Disk space:** about 1.4 GB for the Python environment and 1 GB for the OCR models.
- **For local translation:** [Ollama](https://ollama.com) (about 3.4 GB) and the
  TranslateGemma 12B model (8.1 GB). 16 GB of RAM is the practical minimum. It runs on the
  CPU; no graphics card is needed.
- **Or, for cloud translation:** a free Gemini API key from Google AI Studio. See
  [Gemini setup](docs/configuration.md#gemini-cloud-text-only).

## Quick start

Run these commands in PowerShell.

**1. Get the code**

```powershell
git clone https://github.com/Not-Tan/PixivAutoTranslate.git
cd PixivAutoTranslate
```

**2. Install the backend.** This creates a Python environment in `.venv` at the project root,
where the startup scripts expect it.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".\backend[local-ocr,manga-ocr,cleanup]"
```

**3. Configure it.** Copy the example settings:

```powershell
Copy-Item backend\.env.example backend\.env
```

The example runs in **mock mode**, which shows a demo label instead of a real translation.
To turn on the full pipeline, change these lines in `backend\.env`:

```dotenv
PIXIV_AT_OCR_PROVIDER=paddleocr
PIXIV_AT_MANGA_OCR_ENABLED=true
PIXIV_AT_MANGA_OCR_FORCE_CPU=true
PIXIV_AT_RASTER_RENDERING_ENABLED=true
PIXIV_AT_TYPESETTING_FONT_PATH=C:\Windows\Fonts\arial.ttf
PIXIV_AT_TRANSLATOR_PROVIDER=ollama
```

Every setting is explained in [docs/configuration.md](docs/configuration.md).

**4. Install the translator.** For local translation:

```powershell
winget install Ollama.Ollama
ollama pull translategemma:12b-it-q4_K_M
```

To use Gemini instead, follow [Gemini setup](docs/configuration.md#gemini-cloud-text-only)
and set `PIXIV_AT_TRANSLATOR_PROVIDER=gemini`.

**5. Start the backend**

```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn pixiv_translate.app:app --app-dir src --env-file .env
```

The first start downloads the OCR models (about 1 GB) and takes a few minutes. When it's
ready, open <http://127.0.0.1:8000/health>. You should see something like:

```json
{
  "status": "ok",
  "ocr_provider": "paddleocr",
  "translator_provider": "ollama",
  "translation_model": "translategemma:12b-it-q4_K_M",
  "prewarm": {"ocr": "ready", "manga_ocr": "ready", "translator": "on-demand (startup warmup disabled)"}
}
```

Leave this window open while you read. To start the backend automatically instead, see
[Start with Windows](#start-with-windows).

**6. Load the extension**

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Choose **Load unpacked** and select the `extension` folder.
3. Pin **Pixiv AutoTranslate** to the toolbar.

**7. Translate a page.** Open a Pixiv artwork, click the extension icon and choose
**Translate visible artwork**. A label on the image shows progress. The first page takes
about a minute because the model has to load. Later pages are quicker, and pages you've
already translated appear immediately (see [Speed](#speed)).

## Speed

Measured with the demo page on a laptop (16 GB RAM, CPU only, no graphics card), using
local translation with Ollama:

| Situation | Time |
|---|---|
| Page already translated (saved result) | **under 0.03 s** on the backend; it appears as soon as Pixiv finishes loading the page |
| New page, model already loaded | **17–24 s** |
| New page, model not loaded yet | **about 60 s**, of which about 40 s is loading the model |

Ollama unloads the model after one idle minute, so the first new page after a break is the
slow case again. To keep the model loaded longer, at the cost of memory, raise
`PIXIV_AT_OLLAMA_KEEP_ALIVE` (see [docs/configuration.md](docs/configuration.md#ollama-local)).

## Using the extension

| Popup control | What it does |
|---|---|
| **Auto-translate** | Translates artwork as it scrolls into view. Off by default. |
| **Translate ahead** | With auto-translate on, prepares the next 1–3 pages of the work (2 by default) while you read. |
| **Show translations** | Switches between the translated image and the original. |
| **Translate visible artwork** | Translates what's on screen now. |
| **Translate all pages** | Prepares every page of the work. A label on the page shows progress and has a stop button. Works with auto-translate off, so you can prepare a work now and read it later. |
| **Backend URL** | Where the backend runs. Leave it at `http://127.0.0.1:8000`. |

### Fix a translation

After a page is translated, click **Inspect text** at its upper-right corner. Pick a region
from the list or click a highlighted box on the image. The panel shows the recognised
Japanese, the OCR confidence and the English.

- **Save English** uses your wording and redraws the page, without running OCR or
  translation again.
- **Correct OCR & translate** fixes the Japanese and translates only that region.
- **Retry translation** translates the region again from its saved Japanese.

If the model can't translate a region, that region keeps its Japanese, the rest of the page
still shows, and a warning says how many regions need review.

### Save pages to your phone

The popup's **Save for your phone** section has three buttons:

- **Save current page (PNG)** saves the translated page you're looking at.
- **Download original work** saves Pixiv's untranslated originals.
- **Export saved pages (ZIP)** bundles every translated page of the work you've already
  prepared. It doesn't translate missing pages, so run **Translate all pages** first.

Translated files go to `Downloads\Pixiv AutoTranslate`, and originals go straight to
`Downloads`. To get them onto an iPhone:

1. Install [LocalSend](https://localsend.org/) on Windows and on your iPhone.
2. Connect both to the same trusted Wi-Fi and open LocalSend on both. Allow local-network
   access on the iPhone and private-network access in the Windows firewall if asked.
3. In LocalSend on Windows, choose **Send**, select the PNG or ZIP, pick your iPhone, and
   accept the transfer there.
4. Open the PNGs, or extract the ZIP in the iPhone's Files app.

LocalSend does the transfer; the extension doesn't upload anything or expose the backend to
your network. You don't need the PC running to read the files afterwards. File names, ZIP
contents and limits are described in
[docs/configuration.md](docs/configuration.md#saving-and-exporting).

## Start with Windows

To have the backend start whenever you sign in, run this once from the project folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-autostart.ps1
```

It adds a **Pixiv AutoTranslate Backend** task to Task Scheduler. It needs no administrator
rights, runs without a window, and starts Ollama too if you use it. Close any backend you
started by hand first.

```powershell
# Check that it's running and see recent errors
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\autostart-status.ps1
# Remove automatic startup (keeps your models and saved translations)
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\remove-autostart.ps1
```

More details, including logs and restarting, are in
[docs/configuration.md](docs/configuration.md#automatic-startup).

## Updating

After pulling a new version:

1. Restart the backend. With automatic startup, open Task Scheduler, find **Pixiv
   AutoTranslate Backend**, and choose **End**, then **Run**.
2. Reload the extension at `chrome://extensions`.
3. Fully refresh any open Pixiv tabs.

You never need to delete the cache: results from older versions or other settings are
skipped automatically. See [docs/CHANGELOG.md](docs/CHANGELOG.md) for what changed.

## Troubleshooting

| Problem | What to do |
|---|---|
| "Cannot reach the local backend after five attempts" | Check <http://127.0.0.1:8000/health>. If it doesn't load, start the backend. If it does, the backend was probably too busy to answer, which happens when the computer runs short of memory while the model is loaded. The page still finishes and is saved, so reload it after a minute. Closing other heavy programs helps. |
| The popup reports a version or protocol mismatch | Restart the backend, reload the extension and refresh the Pixiv tab. |
| The backend won't start because port 8000 is in use | Another copy is already running, for example the autostart task plus one you started by hand. Keep only one. |
| The first page is slow | The model is loading. Ollama unloads it after one idle minute, so the first new page after a break is slow again. Saved pages don't need it. |
| Gemini returns a 429 error | You've hit a Gemini rate or quota limit. If the daily quota is used up, wait for it to reset rather than retrying. If it happens often, raise `PIXIV_AT_GEMINI_MIN_REQUEST_INTERVAL_SECONDS`. |
| A translation is wrong | Open **Inspect text** to see whether the Japanese was misread (OCR) or mistranslated. Chrome DevTools → **Console** → `[Pixiv AutoTranslate]` shows the same comparison. The backend log is in `backend\.cache\logs\backend.log`. |

## Limitations

- **Machine translation misses nuance.** In the demo, ちょっと、おじさん ("Hey, mister") was
  misread by OCR and came out as "Just a little bit. Uncle." Use **Inspect text** to fix
  lines like this.
- **Busy backgrounds are harder.** Text in plain speech bubbles cleans up best; text drawn
  over detailed art may leave visible patches.
- **Windows only.** The scripts and instructions target Windows and Chrome.
- **Memory.** The local 12B model uses most of a 16 GB computer's memory while it's loaded.

## Development

```text
extension/   Chrome extension (Manifest V3, no build step)
backend/     FastAPI backend: OCR, translation, cleanup and typesetting
scripts/     Windows autostart scripts
docs/        Configuration, architecture, changelog and images
```

Run the backend tests from the project root:

```powershell
$env:PYTHONPATH = "backend/src"
.\.venv\Scripts\python.exe -m unittest discover backend/tests -v
```

The extension tests need [Node.js](https://nodejs.org) 22 or newer:

```powershell
node --test extension/test/*.test.js
```

- [docs/configuration.md](docs/configuration.md): every setting, the translators, caching and
  exports.
- [docs/architecture.md](docs/architecture.md): how the pipeline works inside.
- [docs/CHANGELOG.md](docs/CHANGELOG.md): release history.

## Privacy and safety

- Images, OCR, cleanup and lettering stay on your computer. With Ollama, translation does
  too. With Gemini, only the recognised text and glossary terms are sent to Google.
- The backend listens only on `127.0.0.1`. Keep it that way: it has no authentication or
  request limits for use on a network.
- Use the extension only for content you're allowed to access, and respect Pixiv's terms,
  creators' rights and reasonable request rates.

## License

[MIT](LICENSE)
