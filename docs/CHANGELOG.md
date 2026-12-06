# Changelog

Notable changes to Pixiv AutoTranslate, newest first. Dates are commit dates.

The extension (`extension/manifest.json`) and the backend
(`backend/pyproject.toml`) usually share a version number, but not always. Where
they differ, both are listed.

**Upgrading:** after any update, restart the backend, reload the unpacked
extension at `chrome://extensions`, and fully refresh open Pixiv tabs. None of
the releases below require deleting the cache: results from older pipeline
revisions or different settings are bypassed automatically.

## 0.7.3 — 2026-10-31

Extension 0.7.3, backend 0.7.1.

### Fixed

- **Download original work** now fetches and validates each original image from
  Pixiv and then saves it through Chrome, instead of passing the image URLs
  straight to Chrome's download manager.

### Changed

- Original pages are saved directly in `Downloads`. Translated pages and ZIP
  exports still go to `Downloads/Pixiv AutoTranslate`.

## 0.7.2 — 2026-10-30

Extension 0.7.2, backend 0.7.1. The extension now needs Chrome's **downloads**
permission.

### Added

- **Save for your phone** in the popup:
  - **Save current page (PNG)** saves the page most visible in the reader.
  - **Download original work** saves Pixiv's untranslated originals.
  - **Export saved pages (ZIP)** bundles the work's cached translated PNGs in
    reading order, with a `README.txt` listing missing pages and pages with
    failed regions. It never runs OCR or translation. Exports are limited to
    1000 pages or 512 MiB.
- Export API: `GET /v1/exports/{work_id}` and
  `GET /v1/exports/{work_id}/download`.
- Cache-first submission: before downloading anything, the extension sends the
  displayed image URL and size to `POST /v1/jobs/cache`. A saved result comes
  back immediately with its PNG, including after a backend restart.

## 0.6.0 — 2026-10-16

### Added

- Optional Gemini API translation (`PIXIV_AT_TRANSLATOR_PROVIDER=gemini`). Only
  recognized text is sent to Google; images, URLs, cookies and account data are
  not. Requests are paced locally (12 seconds apart by default), with at most
  one repair request per page and a shared cooldown after a 429. There are no
  automatic retries or fallbacks.
- `/health` reports the translator provider, model, where translation runs, and
  whether a Gemini key is configured.

### Changed

- The backend now depends on `httpx`. Reinstall with
  `python -m pip install -e .\backend`.
- Results are cached separately for each provider and model.
- The Ollama model is no longer loaded when the backend starts. It loads on the
  first uncached translation and unloads after one idle minute
  (`keep_alive: "1m"`). Set `PIXIV_AT_OLLAMA_PREWARM_ENABLED=true` to warm it at
  startup again.

## 0.5.1 and 0.5.0 — 2026-10-16

Both versions shipped in the same commit.

### Added

- **Inspect text** review panel. For each region it shows the recognized
  Japanese, OCR provider and confidence, and the English, with **Save English**,
  **Correct OCR & translate** and **Retry translation**. (0.5.0)
- Partial results: a region the model cannot translate keeps its Japanese while
  the rest of the page displays, and a warning says how many regions need
  review. (0.5.0)
- Stage cache for OCR output and pre-render translations
  (`.cache/results/stages`, capped at 128 MiB), so corrections and setting
  changes reuse earlier work. (0.5.0)
- OCR reads Pixiv's original-resolution image instead of the `img-master`
  preview, and falls back to the preview if the original is unavailable, slow,
  or larger than 25 MiB. (0.5.1)
- Blank PaddleOCR readings with strong detector evidence get a bounded Manga OCR
  retry. Confident single Japanese characters are kept. (0.5.1)

### Fixed

- Text orientation and crop rotation use the image's actual pixel dimensions,
  so portrait and landscape pages are handled correctly. (0.5.1)

## Unversioned — September 2026

These changes landed while the version number stayed at 0.4.1.

### Added

- Windows automatic startup through Task Scheduler:
  `scripts/install-autostart.ps1`, `autostart-status.ps1` and
  `remove-autostart.ps1`. (2026-09-13)
- `POST /v1/jobs/{id}/cancel`. Queued jobs report how many pages are ahead of
  them, and queued jobs nobody has polled for 180 seconds are skipped.
  (2026-09-14)
- Startup cache cleanup and a disk cap, `PIXIV_AT_RESULT_CACHE_MAX_MB` (1024 by
  default, `0` for no limit). (2026-09-15)
- **Translate ahead** prepares the next pages of a work (two by default) at a
  lower priority than the page on screen. (2026-09-15)
- Prompt priming: a shared instruction prefix is cached once, cutting prompt
  reading from about 7–9 seconds to 1–2 seconds per page on CPU. (2026-09-15)
- **Translate all pages** prepares a whole work, with an on-page progress chip
  and a stop button. (2026-09-23)

### Changed

- More robust Ollama translation recovery. (2026-09-13)
- The background launcher no longer logs every HTTP request, so the startup log
  stays readable. (2026-09-15)

### Fixed

- The 600-second watchdog starts when a page begins processing, so pages
  waiting in the queue no longer time out. (2026-09-14)
- Text touching the right or bottom edge of an image no longer fails the whole
  page. (2026-09-14)
- Glossary near-matches only apply to whole katakana words, so ordinary words
  are no longer rewritten into names. (2026-09-14)
- Single-word sound effects pass the completeness check, and full-width Latin
  output is normalized before typesetting. (2026-09-14)

## 0.4.1 — 2026-07-22

### Added

- Editable terminology glossary, `backend/glossary.json`. Only terms relevant to
  the current page are added to the prompt, and katakana OCR near-misses are
  corrected.
- Manga OCR verification of suspicious OCR blocks.

### Changed

- Translation uses TranslateGemma 12B (`translategemma:12b-it-q4_K_M`).

## 0.4.0 — 2026-07-22

### Changed

- Job protocol 3, with a single quality-only translation path. The Fast/Quality
  selector is removed and the Qwen Fast model is no longer used; you can remove
  it with `ollama rm qwen2.5:1.5b-instruct-q4_K_M`.
- PaddleOCR recognition uses the more accurate `PP-OCRv5_server_rec` model.
- Japanese text is cleaned with adaptive background covers (solid, gradient,
  inpainted or fallback patch).

### Added

- OCR deduplication and per-segment geometry and cleanup diagnostics.

## 0.3.0 — 2026-07-22

### Added

- Fast (Qwen) and Quality (TranslateGemma) translation modes, selectable in the
  popup. Replaced by a single mode in 0.4.0.
- Recovery and splitting of outlined vertical text columns, and dialogue
  grouping by position and ink colour.
- OpenCV Telea inpainting in an isolated worker process.

### Changed

- Manga OCR refinement only runs on blocks that need it.

## 0.2.1 — 2026-07-22

### Changed

- OCR improvements.

### Fixed

- Auto-translate could run before Pixiv's reader layout settled, placing a
  translated image behind the `#1`, `#2`… page viewer.

## 0.2.0 — 2026-07-22

### Added

- Raster cleanup and typesetting: the backend renders a cleaned, typeset PNG
  (`/v1/jobs/{id}/rendered`), with DOM overlays as the fallback.
- Optional selective Manga OCR refinement.
- Result cache keyed by image content hash, and model warmup at startup.
- Merging of vertical text columns into readable blocks, and overlay text that
  fits each box.
- Timing and OCR diagnostics in the backend and the page console.
- Deterministic job completion: protocol 2 job snapshots, a job watchdog, and
  rotating logs in `.cache/logs/backend.log`.
- Extension and protocol versions shown in the popup, with a clear message when
  the extension and backend don't match.

### Changed

- Job status uses bounded polling instead of Server-Sent Events.

### Fixed

- Translations stuck at 85%.
- Older jobs overwriting newer translations of the same image.

## 0.1.0 — 2026-07-18

### Added

- Manifest V3 extension that finds Pixiv artwork and shows translation overlays.
- Local FastAPI backend with a staged pipeline: detection, reading order, OCR,
  translation, text masking and typesetting.
- Mock mode that works with no model downloads, and pluggable OCR and translator
  adapters. PaddleOCR and Ollama providers followed on 2026-07-19.
