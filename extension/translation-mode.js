(function exposeTranslationMode(scope) {
  function normalize(value) {
    return value === "quality" ? "quality" : "fast";
  }

  function applyToEndpoint(endpoint, value) {
    endpoint.searchParams.set("translation_mode", normalize(value));
    return endpoint;
  }

  function changed(previous, next) {
    return normalize(previous) !== normalize(next);
  }

  scope.PixivAutoTranslateMode = Object.freeze({ normalize, applyToEndpoint, changed });
})(globalThis);
