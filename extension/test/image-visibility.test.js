const assert = require("node:assert/strict");

globalThis.location = { pathname: "/en/artworks/137104895", search: "", hash: "#1" };
globalThis.innerWidth = 1200;
globalThis.innerHeight = 800;
require("../image-visibility.js");

function element(tagName, parentElement = null) {
  return {
    tagName,
    parentElement,
    contains(node) {
      let current = node;
      while (current) {
        if (current === this) return true;
        current = current.parentElement;
      }
      return false;
    },
    getRootNode() {
      return {};
    },
  };
}

const rect = { left: 100, top: 100, right: 700, bottom: 700, width: 600, height: 600 };
const pageContainer = element("DIV");
const pageImage = { ...element("IMG", pageContainer), isConnected: true };
const readerContainer = element("DIV");
const readerImage = { ...element("IMG", readerContainer), isConnected: true };
const pageControl = element("BUTTON", pageContainer);
const readerBackdrop = element("DIV");

assert.equal(
  globalThis.PixivAutoTranslateVisibility.routeKey(),
  "/en/artworks/137104895#1"
);

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(pageImage, rect, {
    elementsFromPoint: () => [pageControl, pageImage, pageContainer],
  }),
  true,
  "controls in the artwork container should not hide its overlay"
);

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(pageImage, rect, {
    elementsFromPoint: () => [readerImage, readerContainer, pageImage, pageContainer],
  }),
  false,
  "a page image behind the reader must not expose its overlay"
);

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(pageImage, rect, {
    elementsFromPoint: () => [readerBackdrop, pageImage, pageContainer],
  }),
  false,
  "an opaque reader backdrop must hide the background artwork overlay"
);

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(readerImage, rect, {
    elementsFromPoint: () => [readerImage, readerContainer, pageImage],
  }),
  true,
  "the active reader image should remain translatable"
);

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(pageImage, rect, {
    viewportWidth: 50,
    viewportHeight: 50,
    elementsFromPoint: () => [pageImage],
  }),
  false,
  "offscreen artwork should not be submitted"
);

// Hit testing cannot pierce a closed shadow root, so a shadow host that accepts
// pointer events is reported as the host itself rather than a node inside it.
const batchChip = { ...element("DIV"), dataset: { pixivAutoTranslate: "batch" } };
const overlayHost = { ...element("DIV"), dataset: { pixivAutoTranslate: "overlay" } };
const insideOverlay = {
  ...element("SPAN"),
  getRootNode: () => ({ host: overlayHost }),
};

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(pageImage, rect, {
    elementsFromPoint: () => [batchChip, pageImage, pageContainer],
  }),
  true,
  "the batch progress chip must not count as an occluder"
);

assert.equal(
  globalThis.PixivAutoTranslateVisibility.isImageExposed(pageImage, rect, {
    elementsFromPoint: () => [insideOverlay, pageImage, pageContainer],
  }),
  true,
  "a node inside one of our shadow roots must not count as an occluder"
);

console.log("image-visibility: 7 cases passed");
