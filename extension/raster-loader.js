(() => {
  async function loadRaster(
    url,
    {
      timeoutMs = 10_000,
      fetchImpl = (...args) => fetch(...args),
      abortControllerFactory = () => new AbortController(),
      imageFactory = () => new Image(),
      createObjectURL = (blob) => URL.createObjectURL(blob),
      revokeObjectURL = (objectUrl) => URL.revokeObjectURL(objectUrl),
    } = {}
  ) {
    const controller = abortControllerFactory();
    let objectUrl = null;
    let timeoutId;
    const timeout = new Promise((_, reject) => {
      timeoutId = setTimeout(() => {
        controller.abort();
        reject(new Error("Cleaned image download or decode timed out."));
      }, timeoutMs);
    });
    const operation = (async () => {
      const response = await fetchImpl(url, {
        cache: "no-store",
        signal: controller.signal,
      });
      if (!response.ok) {
        throw new Error(`Cleaned image request failed (${response.status}).`);
      }
      const imageBlob = await response.blob();
      const image = imageFactory();
      image.className = "raster";
      image.alt = "Cleaned and typeset translation";
      objectUrl = createObjectURL(imageBlob);
      image.src = objectUrl;
      await image.decode();
      return { image, objectUrl };
    })();

    try {
      return await Promise.race([operation, timeout]);
    } catch (error) {
      if (objectUrl) revokeObjectURL(objectUrl);
      throw error;
    } finally {
      clearTimeout(timeoutId);
    }
  }

  async function resolveDisplay(result, renderedUrl, options = {}) {
    const fallback = {
      mode: "dom",
      result,
      warning: "Cleaned image unavailable; showing text overlays.",
    };
    if (!result?.rendered_image_available || !renderedUrl) return fallback;
    try {
      return {
        mode: "raster",
        ...(await loadRaster(renderedUrl, options)),
      };
    } catch (error) {
      return { ...fallback, error };
    }
  }

  globalThis.PixivAutoTranslateRaster = Object.freeze({
    loadRaster,
    resolveDisplay,
  });
})();
