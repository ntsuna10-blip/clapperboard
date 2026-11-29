/**
 * Language picker for the ten fixed locales of 拍板.
 *
 * The choice is persisted through `PUT /api/ui-settings` (stored next to the
 * existing provider settings) and the page reloads so the server can render the
 * new locale.  "Auto" clears the stored choice and lets the server follow
 * Accept-Language again.
 */
import { DEFAULT_LOCALE, LOCALES, NATIVE_NAMES, currentSetting, initI18n, t } from "./index.js";
import { installDomTranslation } from "./dom.js";

const SETTINGS_PATH = "/api/ui-settings";
const AUTO = "auto";

async function writeLanguage(language) {
  const response = await fetch(SETTINGS_PATH, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language }),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.message || `HTTP ${response.status}`);
  return payload;
}

function installPicker(setting) {
  const controls = document.querySelector(".theme-controls");
  if (!controls || document.getElementById("ui-language")) return null;
  const label = document.createElement("label");
  label.className = "language-controls";
  label.dataset.i18nSkip = "true";
  const caption = document.createElement("span");
  caption.className = "visually-hidden";
  caption.id = "ui-language-label";
  caption.textContent = t("ui.language");
  const select = document.createElement("select");
  select.id = "ui-language";
  select.setAttribute("aria-labelledby", "ui-language-label");
  select.title = caption.textContent;
  const auto = document.createElement("option");
  auto.value = AUTO;
  auto.textContent = t("ui.auto");
  select.append(auto);
  for (const value of LOCALES) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = NATIVE_NAMES[value] || value;
    select.append(option);
  }
  select.value = setting || AUTO;
  const status = document.createElement("span");
  status.className = "hint";
  status.id = "ui-language-status";
  status.setAttribute("role", "status");
  label.append(caption, select, status);
  controls.insertAdjacentElement("afterend", label);
  let saving = false;
  select.addEventListener("change", () => {
    if (saving) return;
    saving = true;
    const previous = select.value;
    status.textContent = "";
    select.disabled = true;
    const language = select.value === AUTO ? null : select.value;
    writeLanguage(language)
      .then(() => window.location.reload())
      .catch((error) => {
        saving = false;
        select.disabled = false;
        select.value = previous;
        status.textContent = t("ui.save_failed");
        console.warn("[i18n] language save failed", error);
      });
  });
  return select;
}

async function main() {
  const state = await initI18n().catch((error) => {
    console.warn("[i18n] init failed", error);
    return null;
  });
  if (!state) return;
  const select = installPicker(currentSetting());
  window.__LS5_I18N_UI__ = { select, locale: state.locale };
  if (state.locale !== DEFAULT_LOCALE) await installDomTranslation();
}

void main();
