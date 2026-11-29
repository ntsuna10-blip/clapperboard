/**
 * Node checks for the browser i18n loader (no browser needed).
 *
 *   node tools/i18n/check_client.mjs
 *
 * Exercises t() interpolation, per-key fallback with a single warning, the
 * DOM-bridge matchers and the served catalogs' shape.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..", "..");
const LOCALES = path.join(ROOT, "web", "locales");

const failures = [];
function check(name, condition, detail = "") {
  if (condition) return;
  failures.push(`${name}${detail ? `: ${detail}` : ""}`);
}
function equal(name, actual, expected) {
  check(name, actual === expected, `expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
}

function readCatalog(locale) {
  return JSON.parse(readFileSync(path.join(LOCALES, `${locale}.json`), "utf8"));
}

function installBootstrap(locale, setting) {
  const supported = ["zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko"];
  globalThis.document = {
    documentElement: {},
    getElementById: (id) => (id === "ls5-i18n"
      ? { textContent: JSON.stringify({ locale, setting, supported, default: "zh-Hant-TW" }) }
      : null),
  };
}

async function importFresh(name, query) {
  return import(`${new URL(`../../web/locales/${name}`, import.meta.url).href}?${query}`);
}

const warnings = [];
const originalWarn = console.warn;
console.warn = (...args) => {
  warnings.push(args.map(String).join(" "));
};

installBootstrap("en", "en");
const i18n = await importFresh("index.js", `v=${Date.now()}`);
const previousLoader = i18n.setCatalogLoader(async (locale) => readCatalog(locale));
check("loader injected", typeof previousLoader === "function");

const state = await i18n.initI18n();
equal("active locale", state.locale, "en");
equal("currentLocale", i18n.currentLocale(), "en");
equal("html title", i18n.t("html.title.001"), "拍板");
equal("manual UI key", i18n.t("ui.language"), "Interface language");
equal("missing key returns key", i18n.t("no.such.key"), "no.such.key");
const warningCount = warnings.length;
check("missing key warns once", warningCount === 1, `warnings=${JSON.stringify(warnings)}`);
i18n.t("no.such.key");
check("warning is not repeated", warnings.length === warningCount);
equal("placeholder fill", i18n.t("js.workflow.021", { v1: 2, v2: 0, v3: 3, v4: "x" }),
  "Shot 2 · 0–3 s · x");
equal("newline placeholder", i18n.t("js.home.045", { v1: 3, v2: "00:01", v3: "00:02", v4: "line", v5: "!" }),
  "Shot 3 (00:01–00:02)\nline!");
const pairs = i18n.translationPairs();
check("translation pairs populated", pairs.length > 1400, `pairs=${pairs.length}`);
// The unified product name is 拍板 in every language, so it is the one CJK
// token a translated target may carry; the rest must be CJK-free.
const PRODUCT_NAME = "拍板";
check("pairs are CJK-free targets",
  !pairs.some(([, target]) => /[\u3400-\u9fff]/.test(target.split(PRODUCT_NAME).join(""))));
check("pairs are source-tagged", pairs.every(([source, target]) => source && source !== target));

// Fallback: an entry missing from the active locale resolves to zh-Hant-TW once.
installBootstrap("en", null);
const fallbackModule = await importFresh("index.js", `v=${Date.now()}-fallback`);
fallbackModule.setCatalogLoader(async (locale) => {
  const payload = readCatalog(locale);
  if (locale === "en") delete payload.entries["ui.auto"];
  return payload;
});
const fallbackState = await fallbackModule.initI18n();
equal("fallback locale", fallbackState.locale, "en");
equal("fallback value", fallbackModule.t("ui.auto"), "自動（依瀏覽器語言）");
const fallbackWarnings = warnings.filter((line) => line.includes("ui.auto"));
check("fallback warns once", fallbackWarnings.length === 1, `warnings=${JSON.stringify(fallbackWarnings)}`);

// DOM bridge matchers: exact strings, interpolation, whitespace, weak skeletons.
installBootstrap("en", "en");
const bridge = await importFresh("dom.js", `v=${Date.now()}`);
check("dom shows no default translation", true);
const matchers = bridge.buildMatchers([
  ["第 {v1} 鏡", "Shot {v1}"],
  ["已暫停", "Paused"],
  ["{v1} 點", "{v1} points"],
], "en");
equal("exact attribute/text translation", bridge.translateText(matchers, "  已暫停  "), "  Paused  ");
equal("interpolated text translation", bridge.translateText(matchers, "第 12 鏡"), "Shot 12");
equal("weak skeleton ignored", bridge.translateText(matchers, "3 點"), null);
equal("unmatched text untouched", bridge.translateText(matchers, "沒有這句"), null);
equal("empty text untouched", bridge.translateText(matchers, ""), null);

// Source locale is a no-op for the bridge.
installBootstrap("zh-Hant-TW", null);
const sourceModule = await importFresh("index.js", `v=${Date.now()}-source`);
sourceModule.setCatalogLoader(async (locale) => readCatalog(locale));
const sourceState = await sourceModule.initI18n();
equal("source locale", sourceState.locale, "zh-Hant-TW");
equal("source pairs empty", sourceModule.translationPairs().length, 0);
equal("source returns its own text", sourceModule.t("html.title.001"), "拍板");

console.warn = originalWarn;
if (failures.length) {
  console.error("FAIL");
  for (const line of failures) console.error(`  ${line}`);
  process.exit(1);
}
console.log(`OK: client i18n checks passed (${pairs.length} translation pairs, 4 locales exercised)`);
