(() => {
  let active = null;

  function open({ result, onSubmit, onSelect, onClose }) {
    active?.close();
    const host = document.createElement("div");
    host.dataset.pixivAutoTranslate = "inspector";
    const shadow = host.attachShadow({ mode: "closed" });
    shadow.innerHTML = `
      <style>
        :host { all: initial; position: fixed; top: 16px; right: 16px; width: min(360px, calc(100vw - 32px)); z-index: 2147483647; }
        section { box-sizing: border-box; max-height: calc(100vh - 32px); overflow: auto; padding: 18px;
          background: #fff; color: #182230; border: 1px solid #b9c6d5; border-radius: 12px;
          box-shadow: 0 8px 36px #0005; font: 14px/1.4 system-ui, sans-serif; }
        header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
        h2 { margin: 0; font-size: 18px; } label { display: block; margin: 12px 0 5px; font-weight: 600; }
        textarea, select { box-sizing: border-box; width: 100%; border: 1px solid #8394a8; border-radius: 5px;
          background: white; color: #172536; padding: 8px; font: inherit; }
        textarea { min-height: 100px; resize: vertical; } button { cursor: pointer; border: 1px solid #b9c6d5;
          border-radius: 6px; padding: 8px; background: #f2f6fb; color: #152c48; font: inherit; }
        button:disabled { opacity: .5; cursor: wait; } button.primary { background: #086fcb; color: white; border-color: #086fcb; }
        .actions { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 10px; }
        p, small { color: #526174; } p { margin: 8px 0; } output { display: block; margin-top: 12px; white-space: pre-wrap; }
        output.error { color: #a32626; } :focus-visible { outline: 3px solid #53aaff; outline-offset: 2px; }
      </style>
      <section role="dialog" aria-label="Inspect and correct text">
        <header><h2>Inspect text</h2><button id="close" aria-label="Close text inspector">Close</button></header>
        <label for="region">Text region</label><select id="region"></select>
        <p id="meta"></p>
        <label for="source">Recognized Japanese</label><textarea id="source" lang="ja" maxlength="8000" spellcheck="false"></textarea>
        <small id="original"></small>
        <div class="actions"><button id="sourceSave">Correct OCR & translate</button></div>
        <label for="english">English translation</label><textarea id="english" maxlength="8000"></textarea>
        <div class="actions"><button class="primary" id="save">Save English</button><button id="retry">Retry translation</button></div>
        <p>Corrections are saved locally with this image’s cache. Retry uses the saved Japanese; use “Correct OCR & translate” to submit changes above.</p>
        <output id="status" aria-live="polite"></output>
      </section>`;
    const get = (id) => shadow.getElementById(id);
    let current = result;
    let busy = false;
    function selected() { return current.regions.find((r) => r.id === get("region").value); }
    function select(id) {
      const region = current.regions.find((r) => r.id === id);
      if (!region || busy) return;
      get("region").value = id;
      get("source").value = region.source_text;
      get("english").value = region.translated_text;
      get("meta").textContent = `${region.recognition_provider} · OCR confidence ${Math.round(region.confidence * 100)}% · ${region.translation_status || "translated"}`;
      get("original").textContent = region.original_source_text ? `Original OCR: ${region.original_source_text}` : "";
      get("status").textContent = region.translation_error || "";
      get("status").className = region.translation_error ? "error" : "";
      onSelect(id);
    }
    function setBusy(value) {
      busy = value;
      for (const id of ["region", "source", "english", "sourceSave", "save", "retry"]) get(id).disabled = value;
      if (value) { get("status").className = ""; get("status").textContent = "Updating this region…"; }
    }
    function showError(message) {
      setBusy(false);
      get("status").className = "error";
      get("status").textContent = message;
    }
    function update(next) {
      const id = get("region").value;
      current = next;
      setBusy(false);
      get("region").replaceChildren();
      for (const [index, region] of current.regions.entries()) {
        const option = document.createElement("option");
        option.value = region.id;
        option.textContent = `Region ${index + 1}${region.translation_status === "failed" ? " — needs review" : ""}`;
        get("region").append(option);
      }
      select(current.regions.some((r) => r.id === id) ? id : current.regions[0]?.id);
    }
    async function submit(action) {
      if (busy) return;
      const region = selected();
      if (!region) return;
      const text = action === "translation" ? get("english").value.trim() : action === "source" ? get("source").value.trim() : "";
      if (action !== "retry" && !text) return showError("Enter text before saving.");
      setBusy(true);
      try { await onSubmit({ regionId: region.id, action, text }); }
      catch (error) { showError(error.message); }
    }
    function close() {
      host.remove();
      if (active === api) active = null;
      onClose();
    }
    const api = { update, select, close, setBusy, showError };
    get("region").addEventListener("change", () => select(get("region").value));
    get("close").addEventListener("click", close);
    get("save").addEventListener("click", () => void submit("translation"));
    get("sourceSave").addEventListener("click", () => void submit("source"));
    get("retry").addEventListener("click", () => void submit("retry"));
    host.addEventListener("keydown", (event) => { event.stopPropagation(); if (event.key === "Escape") close(); });
    document.documentElement.append(host);
    active = api;
    update(result);
    get("region").focus();
    return api;
  }
  globalThis.PixivAutoTranslateInspector = Object.freeze({ open });
})();
