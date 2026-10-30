(() => {
  // Use CDN page identity, not the reader hash: Pixiv can restore its reader
  // after the underlying artwork page has already painted.
  function currentPage(workId, images, viewport) {
    let chosen = null;
    for (const { url: value, rect } of images) {
      let url;
      try { url = new URL(value); } catch (_) { continue; }
      if (url.protocol !== "https:" || url.hostname !== "i.pximg.net") continue;
      if (!/^\/(?:c\/[^/]+\/)?(?:img-master|img-original)\//.test(url.pathname)) continue;
      const match = /\/(\d+)_p(\d{1,4})(?:_master\d+)?\.(?:png|jpe?g|webp|gif)$/i.exec(url.pathname);
      if (!match || match[1] !== workId) continue;
      const visibleWidth = Math.max(0, Math.min(rect.right, viewport.width) - Math.max(rect.left, 0));
      const visibleHeight = Math.max(0, Math.min(rect.bottom, viewport.height) - Math.max(rect.top, 0));
      const area = visibleWidth * visibleHeight;
      const distance = Math.abs((rect.top + rect.bottom) / 2 - viewport.height / 2);
      if (area > 0 && (!chosen || area > chosen.area || (area === chosen.area && distance < chosen.distance))) {
        chosen = { pageIndex: Number(match[2]), area, distance };
      }
    }
    return chosen?.pageIndex ?? null;
  }

  const api = { currentPage };
  globalThis.PixivAutoTranslateExport = api;
  if (typeof module !== "undefined") module.exports = api;
})();
