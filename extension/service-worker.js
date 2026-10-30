const DEFAULT_SETTINGS = Object.freeze({
  backendUrl: "http://127.0.0.1:8000",
  autoTranslate: false,
  showTranslations: true,
  prefetchPages: 2,
});
const PROTOCOL_VERSION = 3;
const PROTOCOL_MISMATCH_MESSAGE =
  "Extension/backend protocol mismatch. Restart the backend, reload extension 0.7.2, and fully refresh this Pixiv tab.";

// Cache metadata, not image bytes. Sharing the in-flight request also keeps a
// visible page and its prefetch neighbours from fetching the same page list.
const artworkPages = new Map();
const pendingPages = new Map();
const MAX_ORIGINAL_BYTES = 25 * 1024 * 1024;

async function originalImageUrl(displayUrl, displaySize) {
  const match = displayUrl.pathname.match(/\/img-master\/img\/[^?#]+\/(\d+)_p(\d+)_master\d+\.(?:jpe?g|png|webp)$/i);
  if (!match) return null;
  const [, workId, pageNumber] = match;
  const entry = await artworkPageRecords(workId);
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

async function artworkPageRecords(workId) {
  let entry = artworkPages.get(workId);
  if (entry && entry.expires > Date.now()) return entry;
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
      } catch (_) { /* Unavailable metadata is reported by the caller. */ }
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
  return entry;
}

function validatedOriginalUrl(page, workId, pageIndex) {
  try {
    const original = new URL(page?.urls?.original);
    const identity = original.pathname.match(/\/img-original\/img\/(?:\d+\/){6}(\d+)_p(\d+)\.(jpe?g|png|webp|gif)$/i);
    if (original.protocol !== "https:" || original.hostname !== "i.pximg.net" ||
        original.username || original.password || original.port || !identity ||
        identity[1] !== workId || Number(identity[2]) !== pageIndex) return null;
    return { url: original.href, extension: identity[3].toLowerCase().replace("jpeg", "jpg") };
  } catch (_) {
    return null;
  }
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
  if (message?.type === "PIXIV_AT_DOWNLOAD_ORIGINAL_WORK") {
    if (_sender.id !== chrome.runtime.id || _sender.url !== chrome.runtime.getURL("popup.html")) return false;
    downloadOriginalWork(message)
      .then((result) => sendResponse({ ok: true, ...result }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }
  if (message?.type === "PIXIV_AT_EXPORT") {
    // Downloads are initiated only by our popup, never by website scripts.
    if (_sender.id !== chrome.runtime.id || _sender.url !== chrome.runtime.getURL("popup.html")) return false;
    exportSaved(message)
      .then((result) => sendResponse({ ok: true, ...result }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }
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

  if (!edit) {
    const cachedJob = await lookupCachedImage(backend, url.href, displaySize);
    if (cachedJob) return cachedJob;
  }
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

async function lookupCachedImage(backend, imageUrl, displaySize) {
  const request = { source_url: imageUrl };
  if (Number.isInteger(displaySize?.width) && displaySize.width > 0 && displaySize.width <= 100000 &&
      Number.isInteger(displaySize?.height) && displaySize.height > 0 && displaySize.height <= 100000) {
    request.image_width = displaySize.width;
    request.image_height = displaySize.height;
  }
  let payload;
  try {
    const response = await fetch(`${backend}/v1/jobs/cache`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request), signal: AbortSignal.timeout(3_000),
      cache: "no-store", redirect: "error",
    });
    // Old backends or a temporary lookup failure still have the byte-hash path.
    if (!response.ok) return null;
    payload = await response.json();
  } catch (_) {
    return null;
  }
  if (Number(payload?.protocol_version) !== PROTOCOL_VERSION) throw new Error(PROTOCOL_MISMATCH_MESSAGE);
  if (payload.cache_hit === false) return null;
  if (payload.cache_hit !== true || !payload.job?.id || Number(payload.job.protocol_version) !== PROTOCOL_VERSION) {
    throw new Error("Invalid cached-job response. Restart the backend, reload the extension, and refresh this Pixiv tab.");
  }
  return payload.job;
}

async function exportSaved({ kind, workId, pageIndex, expectedPages }) {
  if (typeof workId !== "string" || !/^[1-9][0-9]{0,19}$/.test(workId) || !["page", "work"].includes(kind)) {
    throw new Error("Open a Pixiv artwork page before exporting.");
  }
  if (kind === "page" && (!Number.isInteger(pageIndex) || pageIndex < 0 || pageIndex > 9999)) {
    throw new Error("Scroll to the artwork page you want to save, then try again.");
  }
  const { backendUrl } = await chrome.storage.local.get(DEFAULT_SETTINGS);
  const backend = normalizeBackendUrl(backendUrl);
  const metadataUrl = new URL(`${backend}/v1/exports/${workId}`);
  if (Number.isInteger(expectedPages) && expectedPages > 0 && expectedPages <= 10000) metadataUrl.searchParams.set("expected_pages", expectedPages);
  let response;
  try {
    response = await fetch(metadataUrl.href, { signal: AbortSignal.timeout(10_000), redirect: "error", cache: "no-store" });
  } catch (_) {
    throw new Error("Cannot reach the backend to export. Start or restart the backend and retry.");
  }
  if (response.status === 404) throw new Error("Restart the updated backend for export support, then reload extension 0.7.2 and refresh this Pixiv tab.");
  if (!response.ok) throw new Error(`Backend could not list saved images (${response.status}). Retry the export.`);
  let manifest;
  try { manifest = await response.json(); } catch (_) {
    throw new Error("Could not read the saved-images list. Restart the backend and retry the export.");
  }
  if (!manifest || typeof manifest !== "object") throw new Error("Unexpected export response. Restart the backend and reload this extension.");
  if (manifest.protocol_version !== PROTOCOL_VERSION) throw new Error(PROTOCOL_MISMATCH_MESSAGE);
  if (manifest.export_version !== 1 || manifest.work_id !== workId || !Array.isArray(manifest.pages)) {
    throw new Error("Unexpected export response. Restart the backend and reload this extension.");
  }
  const pages = kind === "page" ? manifest.pages.filter((page) => page.page_index === pageIndex) : manifest.pages;
  if (!pages.length) throw new Error("No saved PNG is available. Translate the page first with raster rendering enabled, then retry.");
  if (pages.length > 1000 || pages.some((page) => !Number.isSafeInteger(page.size_bytes) || page.size_bytes < 8) || pages.reduce((sum, page) => sum + page.size_bytes, 0) > 512 * 1024 * 1024) {
    throw new Error("This export exceeds 1000 pages or 512 MiB. Save individual pages instead.");
  }
  const filename = kind === "page"
    ? `pixiv-${workId}-p${String(pageIndex + 1).padStart(3, "0")}-translated.png`
    : `pixiv-${workId}-translated.zip`;
  const downloadUrl = new URL(`${backend}/v1/exports/${workId}/download`);
  downloadUrl.search = metadataUrl.search;
  if (kind === "page") downloadUrl.searchParams.set("page_index", pageIndex);
  const downloadId = await chrome.downloads.download({
    url: downloadUrl.href, filename: `Pixiv AutoTranslate/${filename}`,
    conflictAction: "uniquify", saveAs: false,
  });
  const warnings = [];
  if (kind === "work") {
    warnings.push(`${pages.length} saved page(s).`);
    if (manifest.missing_pages?.length) warnings.push(`${manifest.missing_pages.length} page(s) missing; see README.txt in the ZIP.`);
    else if (manifest.expected_pages == null) warnings.push("Total page count unknown; this may be incomplete.");
  }
  if (pages.some((page) => page.partial)) warnings.push("Includes partially translated pages.");
  return { downloadId, filename, warning: warnings.join(" ") };
}

async function downloadOriginalWork({ workId, expectedPages }) {
  if (typeof workId !== "string" || !/^[1-9][0-9]{0,19}$/.test(workId)) {
    throw new Error("Open a Pixiv artwork page before downloading originals.");
  }
  const entry = await artworkPageRecords(workId);
  if (!entry?.pages?.length) {
    throw new Error("Could not read this work's Pixiv page list. Sign in to Pixiv, refresh the page, and retry.");
  }
  if (entry.pages.length > 1000) throw new Error("This work has too many pages to download in one run.");
  if (Number.isInteger(expectedPages) && expectedPages > 0 && entry.pages.length !== expectedPages) {
    throw new Error(`Pixiv returned ${entry.pages.length} of ${expectedPages} pages. Refresh the work and retry; no downloads were started.`);
  }
  const files = entry.pages.map((page, index) => validatedOriginalUrl(page, workId, index));
  if (files.some((file) => !file)) {
    throw new Error("Pixiv did not provide a valid original image for every page. No downloads were started.");
  }

  const started = [];
  try {
    for (let offset = 0; offset < files.length; offset += 3) {
      const group = files.slice(offset, offset + 3);
      const downloads = await Promise.all(group.map((file, index) => chrome.downloads.download({
        url: file.url,
        filename: `Pixiv AutoTranslate/pixiv-${workId}-p${String(offset + index + 1).padStart(3, "0")}-original.${file.extension}`,
        conflictAction: "uniquify",
        saveAs: false,
      })));
      started.push(...downloads);
    }
  } catch (error) {
    const detail = error?.message || "Chrome could not start the downloads.";
    if (!started.length) throw new Error(detail);
    throw new Error(`Started ${started.length} of ${files.length} original downloads before Chrome stopped: ${detail}`);
  }
  return { downloadCount: started.length, workId, folder: "Downloads/Pixiv AutoTranslate" };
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
