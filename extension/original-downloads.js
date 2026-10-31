(() => {
  const MAX_PAGES = 1_000;
  const MAX_IMAGE_BYTES = 64 * 1024 * 1024;
  const FETCH_TIMEOUT_MS = 120_000;
  const DOWNLOAD_TIMEOUT_MS = 120_000;
  const IMAGE_PATH = /\/img-original\/img\/(?:\d+\/){6}(\d+)_p(\d+)\.(jpe?g|png|webp|gif)$/i;

  function validateOriginalUrls(workId, expectedPages, originalUrls) {
    if (typeof workId !== "string" || !/^[1-9][0-9]{0,19}$/.test(workId)) {
      throw new Error("Open a Pixiv artwork page before downloading originals.");
    }
    if (!Array.isArray(originalUrls) || !originalUrls.length) {
      throw new Error("Could not read this work's Pixiv page list. Open the work in Pixiv, refresh, and retry.");
    }
    if (originalUrls.length > MAX_PAGES) throw new Error("This work has too many pages to download in one run.");
    if (Number.isInteger(expectedPages) && expectedPages > 0 && originalUrls.length !== expectedPages) {
      throw new Error(`Pixiv returned ${originalUrls.length} of ${expectedPages} pages. Refresh the work and retry; no downloads were started.`);
    }
    const files = originalUrls.map((value, index) => {
      try {
        const url = new URL(value);
        const match = url.pathname.match(IMAGE_PATH);
        if (url.protocol !== "https:" || url.hostname !== "i.pximg.net" || url.username || url.password ||
            url.port || !match || match[1] !== workId || Number(match[2]) !== index) return null;
        return { url: url.href, extension: match[3].toLowerCase().replace("jpeg", "jpg") };
      } catch (_) {
        return null;
      }
    });
    if (files.some((file) => !file)) {
      throw new Error("Pixiv did not provide a valid original image for every page. No downloads were started.");
    }
    return files;
  }

  async function waitForDownload(url, downloadsApi) {
    const expiresAt = Date.now() + DOWNLOAD_TIMEOUT_MS;
    while (Date.now() < expiresAt) {
      const [item] = await downloadsApi.search({ url });
      if (item?.state === "complete") return;
      if (item?.state === "interrupted") {
        throw new Error(item.error ? `Chrome stopped the download (${item.error}).` : "Chrome stopped the download.");
      }
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    throw new Error("Chrome did not finish the image download within two minutes.");
  }

  async function downloadWork({
    workId,
    expectedPages,
    originalUrls,
    fetchImpl = (...args) => fetch(...args),
    downloadsApi = chrome.downloads,
    documentRef = document,
    urlApi = URL,
    onProgress = () => {},
  }) {
    const files = validateOriginalUrls(workId, expectedPages, originalUrls);
    const started = [];

    for (let index = 0; index < files.length; index += 1) {
      const pageNumber = index + 1;
      const file = files[index];
      let objectUrl = null;
      try {
        onProgress(`Downloading original page ${pageNumber} of ${files.length}…`);
        const response = await fetchImpl(file.url, {
          signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
          credentials: "include",
          cache: "no-store",
          redirect: "error",
        });
        if (!response.ok) {
          throw new Error(`Pixiv rejected original page ${pageNumber} (HTTP ${response.status}). Refresh Pixiv and retry.`);
        }
        const blob = await response.blob();
        if (!blob.type.startsWith("image/") || blob.size === 0) {
          throw new Error(`Pixiv did not return an image for page ${pageNumber}.`);
        }
        if (blob.size > MAX_IMAGE_BYTES) {
          throw new Error(`Original page ${pageNumber} is larger than the 64 MiB safe download limit.`);
        }

        objectUrl = urlApi.createObjectURL(blob);
        const anchor = documentRef.createElement("a");
        anchor.href = objectUrl;
        anchor.download = `pixiv-${workId}-p${String(pageNumber).padStart(3, "0")}-original.${file.extension}`;
        anchor.style.display = "none";
        documentRef.body.append(anchor);
        anchor.click();
        anchor.remove();
        await waitForDownload(objectUrl, downloadsApi);
        started.push(pageNumber);
      } catch (error) {
        const detail = error?.message || "Chrome could not save the original image.";
        if (!started.length) throw new Error(detail);
        throw new Error(`Downloaded ${started.length} of ${files.length} original pages before page ${pageNumber} failed: ${detail}`);
      } finally {
        if (objectUrl) urlApi.revokeObjectURL(objectUrl);
      }
    }
    return { downloadCount: started.length, workId };
  }

  globalThis.PixivAutoTranslateOriginalDownloads = Object.freeze({ downloadWork, validateOriginalUrls });
})();
