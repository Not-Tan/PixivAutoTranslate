(() => {
  const MIN_FONT_SIZE_PX = 8;
  const MAX_FONT_SIZE_PX = 30;
  const LINE_HEIGHT = 1.2;
  const FIT_TOLERANCE_PX = 1;

  function innerSize(container) {
    const style = getComputedStyle(container);
    const pixels = (value) => Number.parseFloat(value) || 0;
    const horizontalPadding =
      pixels(style.paddingLeft) + pixels(style.paddingRight);
    const verticalPadding =
      pixels(style.paddingTop) + pixels(style.paddingBottom);
    return {
      width: Math.max(0, container.clientWidth - horizontalPadding),
      height: Math.max(0, container.clientHeight - verticalPadding),
    };
  }

  function applyFontSize(textNode, fontSize) {
    textNode.style.fontSize = `${fontSize}px`;
    textNode.style.lineHeight = String(LINE_HEIGHT);
  }

  function contentFits(textNode, available) {
    return (
      textNode.scrollWidth <= available.width + FIT_TOLERANCE_PX &&
      textNode.scrollHeight <= available.height + FIT_TOLERANCE_PX
    );
  }

  function largestFittingSize(textNode, available, maximum) {
    let low = MIN_FONT_SIZE_PX;
    let high = maximum;
    let best = null;
    while (low <= high) {
      const candidate = Math.floor((low + high) / 2);
      applyFontSize(textNode, candidate);
      if (contentFits(textNode, available)) {
        best = candidate;
        low = candidate + 1;
      } else {
        high = candidate - 1;
      }
    }
    return best;
  }

  function fitText(container, textNode) {
    const available = innerSize(container);
    if (!available.width || !available.height) {
      return { fontSize: 0, fits: false, emergencyWrap: false };
    }

    textNode.style.overflowWrap = "normal";
    textNode.style.wordBreak = "normal";
    const maximum = Math.min(
      MAX_FONT_SIZE_PX,
      Math.max(MIN_FONT_SIZE_PX, Math.floor(available.height * 0.45))
    );
    let fontSize = largestFittingSize(textNode, available, maximum);
    let emergencyWrap = false;

    // Preserve words by default. Only an unbreakable token that cannot fit at
    // the minimum size is allowed to use the less aggressive break-word fallback.
    if (fontSize === null) {
      emergencyWrap = true;
      textNode.style.overflowWrap = "break-word";
      fontSize = largestFittingSize(textNode, available, maximum);
    }

    fontSize ??= MIN_FONT_SIZE_PX;
    applyFontSize(textNode, fontSize);
    const fits = contentFits(textNode, available);
    container.dataset.fontSize = String(fontSize);
    container.dataset.fitStatus = fits ? "fit" : "overflow";
    container.dataset.emergencyWrap = String(emergencyWrap);
    return { fontSize, fits, emergencyWrap };
  }

  globalThis.PixivAutoTranslateTextFit = Object.freeze({ fitText });
})();
