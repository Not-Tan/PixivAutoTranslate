# Pixiv AutoTranslate

An end-to-end skeleton for the in-browser manga translation system described in
`Pixiv Image Translation Program.pdf`.

The repository deliberately uses replaceable mock AI stages. You can load the
browser extension, run the local API, and exercise the complete image-to-overlay
flow before choosing or downloading detection, OCR, translation, and inpainting
models.

## What is included

- `extension/`: a build-free Manifest V3 extension for Pixiv.
- `backend/`: a local FastAPI service with job progress over Server-Sent Events.
- `docs/architecture.md`: component boundaries and the real-model integration
  points.

The extension observes dynamically inserted Pixiv images, asks its service worker
to retrieve the image, submits the bytes to the local API, and renders normalized
translation regions as non-destructive DOM overlays. The API runs a staged mock
pipeline matching the report: detection, reading-order analysis, OCR, contextual
translation, an inpainting hook, and client-render preparation.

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
demo region; it does not perform real OCR or translation yet.

### 3. Run the backend test

```powershell
$env:PYTHONPATH = "backend/src"
python -m unittest discover backend/tests -v
```

## Safety and scope

The scaffold processes images in memory and binds the development server to the
loopback interface. Keep it local unless authentication, request limits, and a
production deployment model are added. Use the extension only for content you
are permitted to access and respect Pixiv's terms, creator rights, and reasonable
request rates.

