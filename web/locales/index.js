/**
 * 拍板 locale loader.
 *
 * Ten languages are fixed by the product specification:
 * zh-Hant-TW (source and default), en, zh-Hans, pt-BR, ja, id, de, ru, fr, ko.
 * Do not add languages here without a product decision.
 *
 * The active locale arrives from the server as `window.__LS5_I18N__` (see
 * i18n.py).  `t(key, vars)` returns the active translation, falls back to the
 * zh-Hant-TW source string and warns once per missing key.  `{v1}`-style
 * placeholders are filled from `vars`.
 *
 * Legacy screens are translated at the DOM level by `dom.js`, which reuses the
 * same catalogs, so existing modules do not need per-string edits.
 */

export const DEFAULT_LOCALE = "zh-Hant-TW";
export const LOCALES = Object.freeze([
  "zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko",
]);
/** Native names are shown as-is in the language picker; they are not translated. */
export const NATIVE_NAMES = Object.freeze({
  "zh-Hant-TW": "繁體中文",
  en: "English",
  "zh-Hans": "简体中文",
  "pt-BR": "Português (Brasil)",
  ja: "日本語",
  id: "Bahasa Indonesia",
  de: "Deutsch",
  ru: "Русский",
  fr: "Français",
  ko: "한국어",
});

const PLACEHOLDER = /\{([A-Za-z0-9_]+)\}/g;
let loader = defaultLoader;
let state = null;
const warned = new Set();

function defaultLoader(locale) {
  return fetch(`/locales/${locale}.json`, { cache: "no-cache" }).then((response) => {
    if (!response.ok) throw new Error(`locale ${locale}: HTTP ${response.status}`);
    return response.json();
  });
}

/** Replace the catalog loader (used by tests). Returns the previous loader. */
export function setCatalogLoader(candidate) {
  const previous = loader;
  loader = candidate || defaultLoader;
  return previous;
}

function bootstrap() {
  if (typeof document === "undefined") return null;
  const element = document.getElementById("ls5-i18n");
  if (!element) return null;
  try {
    const value = JSON.parse(element.textContent || "null");
    return value && typeof value === "object" ? value : null;
  } catch (error) {
    console.warn("[i18n] malformed bootstrap block", error);
    return null;
  }
}

async function loadEntries(locale) {
  const payload = await loader(locale);
  if (!payload || typeof payload.entries !== "object" || !payload.entries) {
    throw new Error(`locale ${locale}: malformed catalog`);
  }
  return payload.entries;
}

/**
 * Load the bootstrap locale (plus the zh-Hant-TW fallback).  Safe to call more
 * than once; later calls resolve to the same promise result.
 */
export function initI18n() {
  if (state) return Promise.resolve(state);
  const boot = bootstrap();
  const requested = boot && LOCALES.includes(boot.locale) ? boot.locale : DEFAULT_LOCALE;
  const setting = boot && LOCALES.includes(boot.setting) ? boot.setting : null;
  return Promise.all([
    loadEntries(requested).catch((error) => {
      console.warn("[i18n]", error);
      return {};
    }),
    requested === DEFAULT_LOCALE
      ? null
      : loadEntries(DEFAULT_LOCALE).catch((error) => {
        console.warn("[i18n]", error);
        return {};
      }),
  ]).then(([entries, fallback]) => {
    state = {
      locale: requested,
      setting,
      entries,
      fallback: fallback || entries,
    };
    if (typeof document !== "undefined" && document.documentElement) {
      document.documentElement.lang = requested;
    }
    return state;
  });
}

function fill(text, values) {
  if (!values) return text;
  return String(text).replace(PLACEHOLDER, (match, name) =>
    (Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : match));
}

/**
 * Translate a catalog key.  Before `initI18n()` resolves the key is returned
 * unchanged; a missing entry falls back to the zh-Hant-TW source value and
 * logs one warning per key.
 */
export function t(key, values) {
  if (!state) return key;
  let text = state.entries[key];
  if (text === undefined) {
    text = state.fallback[key];
    if (text === undefined) {
      if (!warned.has(key)) {
        warned.add(key);
        console.warn(`[i18n] missing key: ${key}`);
      }
      return key;
    }
    if (!warned.has(key)) {
      warned.add(key);
      console.warn(`[i18n] missing ${state.locale} entry for ${key}; using ${DEFAULT_LOCALE}`);
    }
  }
  return fill(text, values);
}

/** The locale currently rendered by the page. */
export function currentLocale() {
  return state ? state.locale : null;
}

/** The persisted choice, or null when the browser language is followed. */
export function currentSetting() {
  return state ? state.setting : null;
}

/** Catalog pairs (source, target) for the DOM bridge; empty for the source locale. */
export function translationPairs() {
  if (!state || state.locale === DEFAULT_LOCALE) return [];
  const pairs = [];
  for (const [key, source] of Object.entries(state.fallback)) {
    const target = state.entries[key];
    if (target !== undefined && target !== source) pairs.push([source, target]);
  }
  return pairs;
}
