/**
 * Legacy DOM bridge for the ten-language 拍板 UI.
 *
 * The existing screen modules build their strings from literal zh-Hant-TW text
 * and are not rewritten yet.  This bridge translates already-rendered text
 * nodes and a few human-read attributes through the same locale catalogs that
 * `t()` uses, so switching the language changes the whole interface without
 * touching every module.  New code should call `t(key, vars)` instead.
 *
 * The bridge is a no-op for zh-Hant-TW (the source locale), so the default
 * experience and every existing test stay byte-identical.  Elements marked
 * `data-i18n-skip` (for example the language picker) are never rewritten.
 */
import { DEFAULT_LOCALE, initI18n, translationPairs } from "./index.js";

const HAN = /[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]/;
const HAN_TEXT = /[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/g;
const ATTRIBUTES = ["title", "placeholder", "aria-label", "alt"];
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEXTAREA", "CODE", "PRE"]);
// Decorative one-character tiles keep their source glyph in every locale.
const SKIP_CLASSES = [".tile", "[data-i18n-skip]"];
const PLACEHOLDER = /\{v(\d+)\}/g;
const MIN_SKELETON_HAN = 2;
const SKIP_SELECTOR = SKIP_CLASSES.join(",");

export function escapeRegex(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function compilePattern(source, target) {
  const parts = [];
  const numbers = [];
  let last = 0;
  let match;
  PLACEHOLDER.lastIndex = 0;
  while ((match = PLACEHOLDER.exec(source)) !== null) {
    parts.push(escapeRegex(source.slice(last, match.index)));
    numbers.push(Number(match[1]));
    last = PLACEHOLDER.lastIndex;
  }
  if (!numbers.length) return null;
  parts.push(escapeRegex(source.slice(last)));
  const skeleton = parts.join("");
  if ((skeleton.match(HAN_TEXT) || []).length < MIN_SKELETON_HAN) return null;
  return {
    regex: new RegExp(`^${parts.join("([\\s\\S]+?)")}$`),
    numbers,
    target,
  };
}

/** Build exact-value and placeholder-pattern matchers from the locale pairs. */
export function buildMatchers(pairs, locale) {
  const exact = new Map();
  const patterns = [];
  for (const [source, target] of pairs) {
    if (!source || source === target) continue;
    if (source.includes("{v")) {
      const compiled = compilePattern(source, target);
      if (compiled) patterns.push(compiled);
    } else {
      exact.set(source, target);
    }
  }
  patterns.sort((a, b) => b.numbers.length - a.numbers.length);
  return { locale, exact, patterns };
}

function renderPattern(pattern, match) {
  const values = {};
  pattern.numbers.forEach((number, index) => {
    values[number] = match[index + 1];
  });
  return pattern.target.replace(PLACEHOLDER, (whole, number) =>
    (Object.prototype.hasOwnProperty.call(values, Number(number)) ? values[Number(number)] : whole));
}

function translateCore(matchers, core) {
  const hit = matchers.exact.get(core);
  if (hit !== undefined) return hit;
  if (!HAN.test(core)) return null;
  for (const pattern of matchers.patterns) {
    const match = pattern.regex.exec(core);
    if (match) return renderPattern(pattern, match);
  }
  return null;
}

/** Translate one source string; returns null when nothing matches. */
export function translateText(matchers, text) {
  if (!text) return null;
  const leading = text.match(/^\s*/)[0];
  const trailing = leading.length === text.length ? "" : text.match(/\s*$/)[0];
  const core = text.slice(leading.length, text.length - trailing.length);
  if (!core) return null;
  const translated = translateCore(matchers, core);
  if (translated === null || translated === core) return null;
  return leading + translated + trailing;
}

function skipped(node) {
  const element = node.nodeType === 1 ? node : node.parentElement;
  if (!element) return false;
  if (SKIP_TAGS.has(element.tagName)) return true;
  if (typeof element.closest === "function" && element.closest(SKIP_SELECTOR)) return true;
  for (let current = element; current; current = current.parentElement) {
    if (current.isContentEditable) return true;
  }
  return false;
}

function translateNode(matchers, node, stats) {
  if (!node || node.nodeType !== 3 || skipped(node)) return;
  const translated = translateText(matchers, node.nodeValue || "");
  if (translated === null) return;
  node.nodeValue = translated;
  stats.nodes += 1;
}

function translateAttribute(matchers, element, name, stats) {
  if (!element || typeof element.getAttribute !== "function" || skipped(element)) return;
  const value = element.getAttribute(name);
  const translated = translateText(matchers, value || "");
  if (translated === null) return;
  element.setAttribute(name, translated);
  stats.attributes += 1;
}

function walk(root, matchers, stats) {
  if (!root) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    translateNode(matchers, node, stats);
  }
  const attributes = root.querySelectorAll
    ? root.querySelectorAll(ATTRIBUTES.map((name) => `[${name}]`).join(","))
    : [];
  for (const element of attributes) {
    for (const name of ATTRIBUTES) translateAttribute(matchers, element, name, stats);
  }
}

/**
 * Install the bridge.  Returns null when the locale is the source locale (no
 * work by design) or when the DOM is unavailable.
 */
export async function installDomTranslation() {
  if (typeof document === "undefined") return null;
  const state = await initI18n();
  if (state.locale === DEFAULT_LOCALE) return null;
  const matchers = buildMatchers(translationPairs(), state.locale);
  if (!matchers.exact.size && !matchers.patterns.length) return null;
  const stats = { nodes: 0, attributes: 0, mutations: 0 };
  walk(document.documentElement, matchers, stats);
  const queue = new Set();
  let scheduled = false;
  const applyMatchers = (activeMatchers, mutation, counters) => {
    if (mutation.type === "characterData") {
      translateNode(activeMatchers, mutation.target, counters);
      return;
    }
    if (mutation.type === "attributes") {
      translateAttribute(activeMatchers, mutation.target, mutation.attributeName, counters);
      return;
    }
    for (const added of mutation.addedNodes) {
      if (added.nodeType === 1) walk(added, activeMatchers, counters);
      else translateNode(activeMatchers, added, counters);
    }
  };
  const flush = () => {
    scheduled = false;
    const pending = Array.from(queue);
    queue.clear();
    for (const mutation of pending) applyMatchers(matchers, mutation, stats);
  };
  const observe = (mutations) => {
    for (const mutation of mutations) queue.add(mutation);
    stats.mutations += mutations.length;
    if (!scheduled) {
      scheduled = true;
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(flush);
      else setTimeout(flush, 0);
    }
  };
  const observer = new MutationObserver(observe);
  observer.observe(document.documentElement, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: ATTRIBUTES,
  });
  return { matchers, stats, observer };
}
