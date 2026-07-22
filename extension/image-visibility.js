(() => {
  function routeKey(locationLike = location) {
    return `${locationLike.pathname}${locationLike.search}${locationLike.hash}`;
  }

  function isOverlayNode(node) {
    const root = node?.getRootNode?.();
    return root?.host?.dataset?.pixivAutoTranslate === "overlay";
  }

  function belongsToImageLayer(node, image) {
    let container = image;
    for (let depth = 0; depth < 4 && container; depth += 1) {
      if (node === container || container.contains?.(node)) return true;
      container = container.parentElement;
    }
    return false;
  }

  function samplePoints(rect, viewportWidth, viewportHeight) {
    const left = Math.max(0, rect.left);
    const top = Math.max(0, rect.top);
    const right = Math.min(viewportWidth, rect.right);
    const bottom = Math.min(viewportHeight, rect.bottom);
    if (right <= left || bottom <= top) return [];

    const insetX = Math.min(12, (right - left) * 0.2);
    const insetY = Math.min(12, (bottom - top) * 0.2);
    const centerX = (left + right) / 2;
    const centerY = (top + bottom) / 2;
    return [
      [centerX, centerY],
      [left + insetX, top + insetY],
      [right - insetX, top + insetY],
      [left + insetX, bottom - insetY],
      [right - insetX, bottom - insetY],
    ];
  }

  function isImageExposed(
    image,
    rect,
    {
      viewportWidth = innerWidth,
      viewportHeight = innerHeight,
      elementsFromPoint = (x, y) => document.elementsFromPoint(x, y),
    } = {}
  ) {
    if (!image?.isConnected || rect.width <= 0 || rect.height <= 0) return false;

    for (const [x, y] of samplePoints(rect, viewportWidth, viewportHeight)) {
      const stack = elementsFromPoint(x, y) || [];
      const topNode = stack.find((node) => !isOverlayNode(node));
      if (topNode && belongsToImageLayer(topNode, image)) return true;
    }
    return false;
  }

  globalThis.PixivAutoTranslateVisibility = Object.freeze({
    isImageExposed,
    routeKey,
  });
})();
