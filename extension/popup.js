const DEFAULT_SETTINGS = {
  backendUrl: "http://127.0.0.1:8000",
  autoTranslate: false,
  showTranslations: true,
  translationMode: "fast",
};

const fields = {
  backendUrl: document.querySelector("#backendUrl"),
  autoTranslate: document.querySelector("#autoTranslate"),
  showTranslations: document.querySelector("#showTranslations"),
  translationMode: document.querySelector("#translationMode"),
};
const status = document.querySelector("#status");
document.querySelector("#version").textContent =
  `Version ${chrome.runtime.getManifest().version} | protocol 2`;

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function notifyContent(settings) {
  const tab = await activeTab();
  if (!tab?.id || !tab.url?.startsWith("https://www.pixiv.net/")) return;
  await chrome.tabs.sendMessage(tab.id, { type: "PIXIV_AT_SETTINGS_CHANGED", settings }).catch(() => {});
}

async function save() {
  const next = {
    backendUrl: fields.backendUrl.value.trim().replace(/\/$/, ""),
    autoTranslate: fields.autoTranslate.checked,
    showTranslations: fields.showTranslations.checked,
    translationMode: globalThis.PixivAutoTranslateMode.normalize(
      fields.translationMode.value
    ),
  };
  await chrome.storage.local.set(next);
  await notifyContent(next);
  status.textContent = "Saved";
}

for (const field of Object.values(fields)) field.addEventListener("change", () => void save());

document.querySelector("#translateVisible").addEventListener("click", async () => {
  await save();
  const tab = await activeTab();
  if (!tab?.id || !tab.url?.startsWith("https://www.pixiv.net/")) {
    status.textContent = "Open a Pixiv page first.";
    return;
  }
  try {
    await chrome.tabs.sendMessage(tab.id, { type: "PIXIV_AT_TRANSLATE_VISIBLE" });
    status.textContent = "Translation requested.";
  } catch (_error) {
    status.textContent = "Reload this Pixiv tab, then try again.";
  }
});

void chrome.storage.local.get(DEFAULT_SETTINGS).then((saved) => {
  fields.backendUrl.value = saved.backendUrl;
  fields.autoTranslate.checked = saved.autoTranslate;
  fields.showTranslations.checked = saved.showTranslations;
  fields.translationMode.value = globalThis.PixivAutoTranslateMode.normalize(
    saved.translationMode
  );
});
