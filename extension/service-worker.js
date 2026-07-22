import "./translation-mode.js";

const DEFAULT_SETTINGS = Object.freeze({
  backendUrl: "http://127.0.0.1:8000",
  autoTranslate: false,
  showTranslations: true,
  translationMode: "fast",
});
const PROTOCOL_VERSION = 2;
const PROTOCOL_MISMATCH_MESSAGE =
  "Extension/backend protocol mismatch. Restart the backend, reload extension 0.3.0, and fully refresh this Pixiv tab.";

chrome.runtime.onInstalled.addListener(async () => {
  const current = await chrome.storage.local.get(DEFAULT_SETTINGS);
  await chrome.storage.local.set(current);
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type !== "PIXIV_AT_SUBMIT_IMAGE") {
    return false;
  }

  submitImage(message.imageUrl)
    .then((job) => sendResponse({ ok: true, job }))
    .catch((error) => sendResponse({ ok: false, error: error.message }));

  return true;
});

async function submitImage(imageUrl) {
  const url = new URL(imageUrl);
  if (url.protocol !== "https:" || url.hostname !== "i.pximg.net") {
    throw new Error("Only HTTPS images from the Pixiv image CDN are accepted.");
  }

  const { backendUrl, translationMode } = await chrome.storage.local.get(DEFAULT_SETTINGS);
  const backend = normalizeBackendUrl(backendUrl);

  const downloadStarted = performance.now();
  const imageResponse = await fetch(url.href, {
    credentials: "include",
    cache: "force-cache",
  });
  if (!imageResponse.ok) {
    throw new Error(`Pixiv image fetch failed (${imageResponse.status}).`);
  }

  const image = await imageResponse.blob();
  const downloadMs = performance.now() - downloadStarted;
  const endpoint = new URL("/v1/jobs", `${backend}/`);
  endpoint.searchParams.set("source_url", url.href);
  endpoint.searchParams.set("download_ms", downloadMs.toFixed(3));
  globalThis.PixivAutoTranslateMode.applyToEndpoint(endpoint, translationMode);

  const jobResponse = await fetch(endpoint.href, {
    method: "POST",
    headers: {
      "Content-Type": image.type || "application/octet-stream",
    },
    body: image,
  });

  if (!jobResponse.ok) {
    const detail = await jobResponse.text();
    throw new Error(`Backend rejected the image (${jobResponse.status}): ${detail}`);
  }

  const job = await jobResponse.json();
  if (Number(job?.protocol_version) !== PROTOCOL_VERSION) {
    throw new Error(PROTOCOL_MISMATCH_MESSAGE);
  }
  return job;
}

function normalizeBackendUrl(value) {
  const url = new URL(value || DEFAULT_SETTINGS.backendUrl);
  if (!["127.0.0.1", "localhost"].includes(url.hostname)) {
    throw new Error("Pixiv AutoTranslate only permits a loopback backend.");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("Backend URL must use HTTP or HTTPS.");
  }
  return url.href.replace(/\/$/, "");
}
