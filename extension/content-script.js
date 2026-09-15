const DEFAULT_SETTINGS = Object.freeze({
  backendUrl: "http://127.0.0.1:8000",
  autoTranslate: false,
  showTranslations: true,
  prefetchPages: 2,
});

const controllers = new Map();
const AUTO_SCAN_DEBOUNCE_MS = 350;
let processedImages = new WeakMap();
let settings = { ...DEFAULT_SETTINGS };
let scanTimer = null;
let activeRoute = globalThis.PixivAutoTranslateVisibility.routeKey();
const prefetcher = globalThis.PixivAutoTranslatePrefetch.createPrefetcher({
  submit: (imageUrl) =>
    chrome.runtime.sendMessage({
      type: "PIXIV_AT_SUBMIT_IMAGE",
      imageUrl,
      priority: "prefetch",
    }),
  watch: (job, pollIntervalMs) =>
    globalThis.PixivAutoTranslateJobs.createJobWatcher({
      backendUrl: settings.backendUrl.replace(/\/$/, ""),
      job,
      pollIntervalMs,
    }),
});

class ImageOverlay {
  constructor(image) {
    this.image = image;
    this.rasterObjectUrl = null;
    this.jobWatcher = null;
    this.jobToken = 0;
    this.submittingToken = null;
    this.route = activeRoute;
    this.host = document.createElement("div");
    this.host.dataset.pixivAutoTranslate = "overlay";
    this.shadow = this.host.attachShadow({ mode: "closed" });
    this.shadow.innerHTML = `
      <style>
        :host { all: initial; position: fixed; z-index: 2147483646; pointer-events: none; }
        .root { position: relative; width: 100%; height: 100%; overflow: hidden; }
        .raster { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
        .status {
          position: absolute; top: 8px; left: 8px; max-width: calc(100% - 16px);
          padding: 6px 9px; border-radius: 7px; background: rgba(17, 24, 39, .88);
          color: white; font: 600 12px/1.35 system-ui, sans-serif;
          box-shadow: 0 2px 10px rgba(0, 0, 0, .25);
        }
        .status.warning { top: auto; bottom: 8px; background: rgba(146, 64, 14, .9); font-weight: 500; }
        .status.error { background: rgba(153, 27, 27, .92); }
        .region {
          position: absolute; display: flex; align-items: center; justify-content: center;
          box-sizing: border-box; overflow: hidden;
          padding: clamp(6px, 2.4%, 14px); border-radius: 6px;
          background: rgba(255, 255, 255, .92); color: #111827; text-align: center;
          font-family: "Segoe UI", system-ui, sans-serif; font-weight: 700;
          text-shadow: 0 1px 0 white; box-shadow: 0 0 0 1px rgba(17, 24, 39, .16);
        }
        .region.paragraph { text-align: left; }
        .region.outlined {
          background: transparent; color: white; border-radius: 0; box-shadow: none;
          text-shadow:
            -1px -1px 0 #17171b, 1px -1px 0 #17171b,
            -1px 1px 0 #17171b, 1px 1px 0 #17171b,
            0 2px 2px rgba(0, 0, 0, .5);
        }
        .region-text {
          display: block; box-sizing: border-box; width: 100%; max-width: 100%;
          margin: 0; white-space: normal; text-wrap: wrap;
          overflow-wrap: normal; word-break: normal; hyphens: none;
          font-size: 8px; line-height: 1.2;
        }
        .hidden { display: none; }
      </style>
      <div class="root"><div class="status">Queued...</div></div>`;
    this.root = this.shadow.querySelector(".root");
    this.status = this.shadow.querySelector(".status");
    document.documentElement.append(this.host);
    this.resizeObserver = new ResizeObserver(() => this.fitRegions());
    this.resizeObserver.observe(this.host);
    this.updatePosition();
  }

  updatePosition() {
    if (!this.image.isConnected) {
      this.destroy();
      return;
    }
    const rect = this.image.getBoundingClientRect();
    const exposed = globalThis.PixivAutoTranslateVisibility.isImageExposed(
      this.image,
      rect
    );
    Object.assign(this.host.style, {
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
      display: settings.showTranslations && exposed ? "block" : "none",
    });
  }

  setProgress(event) {
    this.status.className = "status";
    const percent = Math.round((event.progress || 0) * 100);
    this.status.textContent = `${event.message || event.stage} (${percent}%)`;
  }

  async render(result, renderedUrl = null, jobToken = this.jobToken) {
    if (!this.isCurrentJob(jobToken)) return;
    this.root.querySelectorAll(".region").forEach((node) => node.remove());
    this.root.querySelector(".raster")?.remove();
    this.revokeRasterUrl();
    if (result.rendered_image_available && renderedUrl) {
      this.status.className = "status";
      this.status.textContent = "Loading cleaned translation...";
    }
    const display = await globalThis.PixivAutoTranslateRaster.resolveDisplay(
      result,
      renderedUrl,
      { imageFactory: () => document.createElement("img") }
    );
    if (!this.isCurrentJob(jobToken)) {
      if (display.objectUrl) URL.revokeObjectURL(display.objectUrl);
      return;
    }
    if (display.mode === "raster") {
      this.rasterObjectUrl = display.objectUrl;
      this.root.prepend(display.image);
      this.status.classList.add("hidden");
      return;
    }
    if (display.error) {
      console.warn(
        "[Pixiv AutoTranslate] Raster display failed; using DOM overlays.",
        display.error
      );
    }
    this.revokeRasterUrl();
    this.renderDomRegions(result, display.warning);
  }

  renderDomRegions(result, warning = null) {
    for (const region of result.regions || []) {
      const node = document.createElement("div");
      node.className = "region";
      const paragraph = String(region.translated_text || "")
        .replace(/\s+/g, " ")
        .trim();
      node.classList.toggle("paragraph", paragraph.length > 48);
      node.classList.toggle(
        "outlined",
        false
      );
      const textNode = document.createElement("span");
      textNode.className = "region-text";
      textNode.textContent = paragraph;
      node.append(textNode);
      node.title = region.source_text;
      const box =
        region.bubble_bbox || region.overlay_bbox || region.source_bbox || region.bbox;
      Object.assign(node.style, {
        left: `${box.x * 100}%`,
        top: `${box.y * 100}%`,
        width: `${box.width * 100}%`,
        height: `${box.height * 100}%`,
      });
      this.root.append(node);
    }
    if (warning) {
      this.status.className = "status warning";
      this.status.textContent = warning;
    } else {
      this.status.classList.add("hidden");
    }
    requestAnimationFrame(() => this.fitRegions());
  }

  revokeRasterUrl() {
    if (!this.rasterObjectUrl) return;
    URL.revokeObjectURL(this.rasterObjectUrl);
    this.rasterObjectUrl = null;
  }

  beginJob() {
    this.jobWatcher?.cancel();
    this.jobWatcher = null;
    this.jobToken += 1;
    return this.jobToken;
  }

  installJobWatcher(jobToken, watcher) {
    if (!this.isCurrentJob(jobToken)) {
      watcher.cancel();
      return;
    }
    this.jobWatcher = watcher;
  }

  clearJobWatcher(jobToken, watcher) {
    if (this.isCurrentJob(jobToken) && this.jobWatcher === watcher) {
      this.jobWatcher = null;
    }
  }

  isCurrentJob(jobToken) {
    return (
      this.jobToken === jobToken &&
      this.host.isConnected &&
      this.route === activeRoute
    );
  }

  isWorking() {
    return this.submittingToken !== null || this.jobWatcher !== null;
  }

  fitRegions() {
    for (const node of this.root.querySelectorAll(".region")) {
      const textNode = node.querySelector(".region-text");
      if (!textNode) continue;
      const fitKey = `${node.clientWidth}x${node.clientHeight}:${textNode.textContent}`;
      if (node.dataset.fitKey === fitKey) continue;
      node.dataset.fitKey = fitKey;
      globalThis.PixivAutoTranslateTextFit.fitText(node, textNode);
    }
  }

  fail(message) {
    this.status.className = "status error";
    this.status.textContent = message;
  }

  destroy() {
    this.resizeObserver.disconnect();
    this.jobToken += 1;
    this.jobWatcher?.cancel();
    this.jobWatcher = null;
    this.revokeRasterUrl();
    this.host.remove();
    controllers.delete(this.image);
  }
}

async function translateImage(image, force = false) {
  const imageUrl = image.currentSrc || image.src;
  if (
    !isCandidate(image, imageUrl) ||
    (!force && processedImages.get(image) === imageUrl)
  ) {
    return;
  }

  processedImages.set(image, imageUrl);
  const overlay = controllers.get(image) || new ImageOverlay(image);
  controllers.set(image, overlay);
  overlay.status.classList.remove("hidden");
  overlay.status.className = "status";
  overlay.status.textContent = "Fetching source image...";
  const jobToken = overlay.beginJob();
  overlay.submittingToken = jobToken;

  let response;
  try {
    response = await chrome.runtime.sendMessage({
      type: "PIXIV_AT_SUBMIT_IMAGE",
      imageUrl,
    });
  } catch (_error) {
    if (overlay.isCurrentJob(jobToken)) {
      overlay.fail(
        "The extension was reloaded or its service worker is unavailable. Reload this Pixiv tab, then try again."
      );
    }
    return;
  } finally {
    if (overlay.submittingToken === jobToken) overlay.submittingToken = null;
  }

  if (!overlay.isCurrentJob(jobToken)) return;

  if (!response?.ok) {
    overlay.fail(
      response?.error ||
        "The extension service worker did not respond. Reload this Pixiv tab, then try again."
    );
    return;
  }

  watchJob(response.job, overlay, jobToken);
}

function watchJob(job, overlay, jobToken) {
  const backend = settings.backendUrl.replace(/\/$/, "");
  let watcher;
  watcher = globalThis.PixivAutoTranslateJobs.createJobWatcher({
    backendUrl: backend,
    job,
    onProgress(event) {
      if (!overlay.isCurrentJob(jobToken) || overlay.jobWatcher !== watcher) return;
      overlay.setProgress(event);
      if (event.stage === "recognizing") logOcrDiagnostics(event.payload);
    },
    onCompleted(result) {
      if (!overlay.isCurrentJob(jobToken) || overlay.jobWatcher !== watcher) return;
      overlay.clearJobWatcher(jobToken, watcher);
      logDiagnostics(result);
      const renderedUrl = job.rendered_url
        ? `${backend}${job.rendered_url}`
        : null;
      void overlay.render(result, renderedUrl, jobToken);
      prefetchUpcomingPages();
    },
    onFailed(message) {
      if (!overlay.isCurrentJob(jobToken) || overlay.jobWatcher !== watcher) return;
      overlay.clearJobWatcher(jobToken, watcher);
      overlay.fail(message || "Translation failed.");
      prefetchUpcomingPages();
    },
  });
  overlay.installJobWatcher(jobToken, watcher);
}

function logOcrDiagnostics(payload) {
  if (!payload) return;
  console.groupCollapsed(
    `[Pixiv AutoTranslate] OCR recognized ${payload.region_count || 0} region(s)`
  );
  console.table([payload.ocr_timings_ms || {}]);
  console.table(payload.recognized_text || []);
  console.table(payload.text_blocks || []);
  console.groupEnd();
}

function logDiagnostics(result) {
  const timings = result.diagnostics || {};
  const regions = (result.regions || []).map((region) => ({
    id: region.id,
    source_text: region.source_text,
    source_segments: region.source_segments,
    source_bbox: region.source_bbox,
    overlay_bbox: region.overlay_bbox,
    translated_text: region.translated_text,
    confidence: Number(region.confidence || 0).toFixed(4),
    orientation: region.orientation,
    recognition_provider: region.recognition_provider,
    bubble_bbox: region.bubble_bbox,
    cleanup_mode: region.cleanup_mode,
    covered_pixels: region.covered_pixels,
    typeset_font_size: region.typeset_font_size,
  }));
  console.groupCollapsed(
    `[Pixiv AutoTranslate] ${regions.length} OCR region(s), ` +
      `${Math.round(timings.backend_pipeline_ms || 0)} ms backend`
  );
  console.table([timings]);
  console.table(regions);
  console.groupEnd();
}

function isCandidate(image, imageUrl) {
  if (!imageUrl) return false;
  let url;
  try {
    url = new URL(imageUrl);
  } catch {
    return false;
  }
  if (url.hostname !== "i.pximg.net") return false;
  const width = image.naturalWidth || image.width;
  const height = image.naturalHeight || image.height;
  return width >= 400 && height >= 400;
}

function exposedArtwork() {
  return [...document.images].filter(
    (image) =>
      isCandidate(image, image.currentSrc || image.src) &&
      globalThis.PixivAutoTranslateVisibility.isImageExposed(
        image,
        image.getBoundingClientRect()
      )
  );
}

function scanVisible(force = false) {
  for (const image of exposedArtwork()) void translateImage(image, force);
}

function prefetchUpcomingPages() {
  const pagesAhead = settings.autoTranslate ? Number(settings.prefetchPages) || 0 : 0;
  if (pagesAhead <= 0) {
    prefetcher.cancelAll();
    return;
  }
  // Pages on screen come first; prefetching resumes once they are done.
  for (const overlay of controllers.values()) {
    if (overlay.isWorking()) return;
  }
  prefetcher.update({
    workId: globalThis.PixivAutoTranslatePrefetch.workIdFromRoute(),
    visibleUrls: exposedArtwork().map((image) => image.currentSrc || image.src),
    pagesAhead,
  });
}

function scheduleScan() {
  if (scanTimer !== null) clearTimeout(scanTimer);
  scanTimer = setTimeout(() => {
    scanTimer = null;
    if (settings.autoTranslate) scanVisible();
    prefetchUpcomingPages();
  }, AUTO_SCAN_DEBOUNCE_MS);
}

function reconcileRoute() {
  const nextRoute = globalThis.PixivAutoTranslateVisibility.routeKey();
  if (nextRoute === activeRoute) return;
  activeRoute = nextRoute;
  processedImages = new WeakMap();
  for (const overlay of [...controllers.values()]) overlay.destroy();
  // Page flips within a work keep its prefetched pages; leaving it drops them.
  prefetcher.followWork(globalThis.PixivAutoTranslatePrefetch.workIdFromRoute());
  scheduleScan();
}

function updateOverlayPositions() {
  reconcileRoute();
  for (const overlay of controllers.values()) overlay.updatePosition();
  requestAnimationFrame(updateOverlayPositions);
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "PIXIV_AT_TRANSLATE_VISIBLE") {
    scanVisible(true);
    sendResponse({ ok: true });
  } else if (message?.type === "PIXIV_AT_SETTINGS_CHANGED") {
    settings = { ...settings, ...message.settings };
    controllers.forEach((overlay) => overlay.updatePosition());
    // Also cancels prefetched pages when auto-translate or prefetching is off.
    scheduleScan();
    sendResponse({ ok: true });
  }
});

const observer = new MutationObserver(scheduleScan);
observer.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["src", "srcset"] });
addEventListener("scroll", scheduleScan, { passive: true });
addEventListener("resize", scheduleScan, { passive: true });

void chrome.storage.local.get(DEFAULT_SETTINGS).then((saved) => {
  settings = saved;
  if (settings.autoTranslate) scheduleScan();
  updateOverlayPositions();
});
