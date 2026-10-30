const DEFAULT_SETTINGS = {
  backendUrl: "http://127.0.0.1:8000",
  autoTranslate: false,
  showTranslations: true,
  prefetchPages: 2,
};

const fields = {
  backendUrl: document.querySelector("#backendUrl"),
  autoTranslate: document.querySelector("#autoTranslate"),
  showTranslations: document.querySelector("#showTranslations"),
  prefetchPages: document.querySelector("#prefetchPages"),
};
const translateAll = document.querySelector("#translateAll");
const status = document.querySelector("#status");
const exportPage = document.querySelector("#exportPage");
const exportWork = document.querySelector("#exportWork");
const downloadOriginals = document.querySelector("#downloadOriginals");
const exportStatus = document.querySelector("#exportStatus");
const BATCH_REASONS = {
  "no-tab": "Open a Pixiv artwork page first.",
  stale: "Reload this extension at chrome://extensions, then refresh this tab.",
  "no-image": "Open a multi-page artwork page.",
  "no-work": "Open a Pixiv artwork page first.",
  "single-page": "This work has a single page.",
  "unsupported-image": "This artwork cannot be translated page by page.",
  "already-running": "Already translating this work.",
};
// A message about something the user just did outranks the polled hint.
let holdStatusUntil = 0;

function setStatus(text) {
  status.textContent = text;
  holdStatusUntil = Date.now() + 3_000;
}

function setHint(text) {
  if (Date.now() < holdStatusUntil) return;
  status.textContent = text;
}
document.querySelector("#version").textContent =
  `Version ${chrome.runtime.getManifest().version} | protocol 3`;

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function notifyContent(settings) {
  const tab = await activeTab();
  if (!tab?.id || !tab.url?.startsWith("https://www.pixiv.net/")) return;
  await chrome.tabs.sendMessage(tab.id, { type: "PIXIV_AT_SETTINGS_CHANGED", settings }).catch(() => {});
}

async function pixivTab() {
  const tab = await activeTab();
  return tab?.id && tab.url?.startsWith("https://www.pixiv.net/") ? tab : null;
}

// Distinguishes "not a Pixiv tab" from "this tab is running no, or an outdated,
// content script", because the fix for each is completely different.
async function sendToTab(message) {
  const tab = await pixivTab();
  if (!tab) return { unreachable: "no-tab" };
  try {
    // A content script from before this version has no listener for the batch
    // messages, so it never answers and the port closes.
    return (await chrome.tabs.sendMessage(tab.id, message)) ?? { unreachable: "stale" };
  } catch (_error) {
    return { unreachable: "stale" };
  }
}

// Returns the hint that belongs under the button for this state.
function describeBatch(reply) {
  if (reply?.unreachable) {
    translateAll.disabled = true;
    translateAll.textContent = "Translate all pages";
    delete translateAll.dataset.running;
    return BATCH_REASONS[reply.unreachable];
  }
  const { state, work } = reply;
  if (state.active) {
    translateAll.disabled = false;
    translateAll.dataset.running = "true";
    translateAll.textContent = state.total
      ? `Stop (${state.settled} / ${state.total})`
      : `Stop (${state.settled})`;
    return "";
  }
  delete translateAll.dataset.running;
  translateAll.textContent =
    work.ok && work.total ? `Translate all ${work.total} pages` : "Translate all pages";
  const blocked = !work.ok ? work.reason : work.total === 1 ? "single-page" : null;
  translateAll.disabled = blocked !== null;
  return blocked === null ? "" : BATCH_REASONS[blocked] || "";
}

async function refreshBatch() {
  setHint(describeBatch(await sendToTab({ type: "PIXIV_AT_BATCH_STATUS" })));
}

async function save() {
  const next = {
    backendUrl: fields.backendUrl.value.trim().replace(/\/$/, ""),
    autoTranslate: fields.autoTranslate.checked,
    showTranslations: fields.showTranslations.checked,
    prefetchPages: Number(fields.prefetchPages.value),
  };
  await chrome.storage.local.set(next);
  await notifyContent(next);
  setStatus("Saved");
}

for (const field of Object.values(fields)) field.addEventListener("change", () => void save());

document.querySelector("#translateVisible").addEventListener("click", async () => {
  await save();
  const tab = await activeTab();
  if (!tab?.id || !tab.url?.startsWith("https://www.pixiv.net/")) {
    setStatus("Open a Pixiv page first.");
    return;
  }
  try {
    await chrome.tabs.sendMessage(tab.id, { type: "PIXIV_AT_TRANSLATE_VISIBLE" });
    setStatus("Translation requested.");
  } catch (_error) {
    setStatus("Reload this Pixiv tab, then try again.");
  }
});

translateAll.addEventListener("click", async () => {
  await save();
  const running = translateAll.dataset.running === "true";
  const reply = await sendToTab({
    type: running ? "PIXIV_AT_BATCH_STOP" : "PIXIV_AT_BATCH_START",
  });
  if (reply?.unreachable) {
    setStatus(BATCH_REASONS[reply.unreachable]);
  } else if (running) {
    // The page already processing finishes into the cache; only queued ones drop.
    setStatus("Stopping after the current page.");
  } else if (reply.ok) {
    setStatus(
      reply.total ? `Translating ${reply.total} pages.` : "Translating this work."
    );
  } else {
    setStatus(BATCH_REASONS[reply.reason] || "Cannot translate this work.");
  }
  await refreshBatch();
});

void refreshBatch();
setInterval(() => void refreshBatch(), 1_000);

async function exportSaved(kind) {
  exportPage.disabled = exportWork.disabled = true;
  exportStatus.textContent = "Finding saved translations…";
  try {
    const context = await sendToTab({ type: "PIXIV_AT_EXPORT_CONTEXT" });
    if (context.unreachable) throw new Error(BATCH_REASONS[context.unreachable]);
    if (!context.ok) throw new Error(context.error || "Refresh this Pixiv tab and try again.");
    if (kind === "page" && context.pageIndex === null) throw new Error("Scroll to the artwork page you want to save, then try again.");
    const reply = await chrome.runtime.sendMessage({ type: "PIXIV_AT_EXPORT", kind,
      workId: context.workId, pageIndex: context.pageIndex, expectedPages: context.expectedPages });
    if (!reply) throw new Error("Reload the updated extension and refresh this Pixiv tab.");
    if (!reply.ok) throw new Error(reply.error || "Export failed. Check that the backend is running.");
    exportStatus.textContent = `Download started: ${reply.filename}. ${reply.warning || ""} Check Chrome Downloads (Ctrl+J), then send the file with LocalSend.`;
  } catch (error) {
    exportStatus.textContent = error.message || "Reload this extension and refresh the Pixiv tab, then retry.";
  } finally {
    exportPage.disabled = exportWork.disabled = false;
  }
}

async function downloadOriginalWork() {
  downloadOriginals.disabled = true;
  exportStatus.textContent = "Finding original pages…";
  try {
    const context = await sendToTab({ type: "PIXIV_AT_EXPORT_CONTEXT" });
    if (context.unreachable) throw new Error(BATCH_REASONS[context.unreachable]);
    if (!context.ok) throw new Error(context.error || "Refresh this Pixiv tab and try again.");
    const reply = await chrome.runtime.sendMessage({ type: "PIXIV_AT_DOWNLOAD_ORIGINAL_WORK",
      workId: context.workId, expectedPages: context.expectedPages });
    if (!reply) throw new Error("Reload the updated extension and refresh this Pixiv tab.");
    if (!reply.ok) throw new Error(reply.error || "Could not start the original image downloads.");
    exportStatus.textContent = `Started ${reply.downloadCount} original image download(s) from Pixiv. Find them in Downloads / original-${reply.workId}.`;
  } catch (error) {
    exportStatus.textContent = error.message || "Refresh the Pixiv tab, then retry.";
  } finally {
    downloadOriginals.disabled = false;
  }
}

exportPage.addEventListener("click", () => void exportSaved("page"));
exportWork.addEventListener("click", () => void exportSaved("work"));
downloadOriginals?.addEventListener("click", () => void downloadOriginalWork());

void chrome.storage.local.get(DEFAULT_SETTINGS).then((saved) => {
  fields.backendUrl.value = saved.backendUrl;
  fields.autoTranslate.checked = saved.autoTranslate;
  fields.showTranslations.checked = saved.showTranslations;
  fields.prefetchPages.value = String(saved.prefetchPages);
  void chrome.storage.local.remove?.("translationMode");
});
