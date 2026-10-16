const DEFAULT_SETTINGS = Object.freeze({
  backendUrl: "http://127.0.0.1:8000",
  autoTranslate: false,
  showTranslations: true,
  prefetchPages: 2,
});
const PROTOCOL_VERSION = 3;
const PROTOCOL_MISMATCH_MESSAGE =
  "Extension/backend protocol mismatch. Restart the backend, reload extension 0.6.0, and fully refresh this Pixiv tab.";

// Cache metadata, not image bytes. Sharing the in-flight request also keeps a
// visible page and its prefetch neighbours from fetching the same page list.
const artworkPages = new Map();
const pendingPages = new Map();
const MAX_ORIGINAL_BYTES = 25 * 1024 * 1024;

async function originalImageUrl(displayUrl, displaySize) {
  const match = displayUrl.pathname.match(/\/img-master\/img\/[^?#]+\/(\d+)_p(\d+)_master\d+\.(?:jpe?g|png|webp)$/i);
  if (!match) return null;
  const [, workId, pageNumber] = match;
  let entry = artworkPages.get(workId);
  if (!entry || entry.expires <= Date.now()) {
    if (!pendingPages.has(workId)) {
      const request = (async () => {
        let pages = null;
        try {
          const response = await fetch(`https://www.pixiv.net/ajax/illust/${workId}/pages`, {
            signal: AbortSignal.timeout(3_000), credentials: "include",
          });
          if (response.ok) {
            const payload = await response.json();
            if (!payload.error && Array.isArray(payload.body)) pages = payload.body;
          }
        } catch (_) { /* Private/unavailable metadata must not block translation. */ }
        const value = { pages, expires: Date.now() + (pages ? 300_000 : 30_000) };
        artworkPages.delete(workId);
        artworkPages.set(workId, value);
        while (artworkPages.size > 32) artworkPages.delete(artworkPages.keys().next().value);
        return value;
      })();
      pendingPages.set(workId, request);
      void request.finally(() => pendingPages.delete(workId));
    }
    entry = await pendingPages.get(workId);
  }
  try {
    const page = entry.pages?.[Number(pageNumber)];
    // A square/cropped thumbnail is not geometrically interchangeable with a
    // full page. Keep that preview so normalized overlay boxes still line up.
    if (displaySize?.width > 0 && displaySize?.height > 0 && page?.width > 0 && page?.height > 0 &&
        Math.abs((displaySize.width / displaySize.height) / (page.width / page.height) - 1) > 0.02) return null;
    const original = new URL(page?.urls?.original);
    const identity = original.pathname.match(/\/img-original\/img\/[^?#]+\/(\d+)_p(\d+)\.(?:jpe?g|png|webp|gif)$/i);
    if (original.protocol === "https:" && original.hostname === "i.pximg.net" &&
        !original.username && !original.password && !original.port && identity &&
        identity[1] === workId && Number(identity[2]) === Number(pageNumber)) {
      return original.href;
    }
  } catch (_) { /* Missing/malformed URLs fall back to the displayed image. */ }
  return null;
}

async function fetchSourceImage(url, preferOriginal, displaySize) {
  const original = preferOriginal ? await originalImageUrl(url, displaySize) : null;
  const candidates = original ? [original, url.href] : [url.href];
  for (const candidate of candidates) {
    const optional = candidate !== url.href;
    try {
      const response = await fetch(candidate, {
        signal: AbortSignal.timeout(optional ? 8_000 : 30_000),
        credentials: "include", cache: "force-cache",
      });
      if (!response.ok) {
        const error = new Error(`Pixiv image fetch failed (${response.status}).`);
        error.status = response.status;
        throw error;
      }
      if (optional && Number(response.headers?.get("content-length")) > MAX_ORIGINAL_BYTES) {
        await response.body?.cancel();
        continue;
      }
      const image = await response.blob();
      if (optional && (!image.type.startsWith("image/") || !image.size || image.size > MAX_ORIGINAL_BYTES)) continue;
      return { image, sourceUrl: candidate };
    } catch (error) {
      // The final preview's status (not an optional original's 404) tells the
      // prefetcher whether it has reached the last page of the work.
      if (!optional) throw error;
    }
  }
}

chrome.runtime.onInstalled.addListener(async () => {
  const current = await chrome.storage.local.get(DEFAULT_SETTINGS);
  await chrome.storage.local.set(current);
  await chrome.storage.local.remove("translationMode");
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!["PIXIV_AT_SUBMIT_IMAGE", "PIXIV_AT_EDIT_REGION"].includes(message?.type)) {
    return false;
  }

  submitImage(message.imageUrl, message.priority, message.type === "PIXIV_AT_EDIT_REGION" ? message : null, message.imageSize)
    .then((job) => sendResponse({ ok: true, job }))
    .catch((error) =>
      sendResponse({ ok: false, error: error.message, status: error.status })
    );

  return true;
});

async function submitImage(imageUrl, priority = "visible", edit = null, displaySize = null) {
  const url = new URL(imageUrl);
  if (url.protocol !== "https:" || url.hostname !== "i.pximg.net") {
    throw new Error("Only HTTPS images from the Pixiv image CDN are accepted.");
  }

  const { backendUrl } = await chrome.storage.local.get(DEFAULT_SETTINGS);
  const backend = normalizeBackendUrl(backendUrl);

  const downloadStarted = performance.now();
  if (edit && (!/^[a-f0-9]{32}$/.test(edit.jobId) || !/^region-[1-9][0-9]*$/.test(edit.regionId))) {
    throw new Error("This review session is invalid. Translate the image again.");
  }
  // Corrections must use exactly the source URL of the completed result. A
  // fresh resolution could choose different bytes and invalidate its boxes.
  const { image, sourceUrl } = await fetchSourceImage(url, !edit, displaySize);
  const downloadMs = performance.now() - downloadStarted;
  const endpoint = new URL(edit ? `/v1/jobs/${edit.jobId}/regions/${edit.regionId}` : "/v1/jobs", `${backend}/`);
  if (edit) {
    endpoint.searchParams.set("action", edit.action);
    endpoint.searchParams.set("text", edit.text || "");
  }
  endpoint.searchParams.set("source_url", sourceUrl);
  endpoint.searchParams.set("download_ms", downloadMs.toFixed(3));
  if (priority === "prefetch") endpoint.searchParams.set("priority", "prefetch");

  const jobResponse = await fetch(endpoint.href, {
    signal: AbortSignal.timeout(30_000),
    method: "POST",
    headers: {
      "Content-Type": image.type || "application/octet-stream",
    },
    body: image,
  });

  if (!jobResponse.ok) {
    let detail = await jobResponse.text();
    try { detail = JSON.parse(detail).detail || detail; } catch (_) {}
    if (edit && jobResponse.status === 404) detail = "Restart the updated backend, refresh this Pixiv tab, and translate the image again to inspect it.";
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
