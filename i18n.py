"""Server-side locale catalog for 拍板 (ten supported languages).

The same JSON files under ``web/locales/`` feed three consumers:

* this module – Python output: HTML pages and JSON ``message`` values;
* ``web/locales/index.js`` – the browser ``t()`` loader and legacy DOM bridge;
* ``tools/i18n/extract.py`` – regenerates ``zh-Hant-TW.json`` from the sources.

``zh-Hant-TW`` is the source locale: its values are the literal strings in the
code, so with ``zh-Hant-TW`` selected every render path returns its input
unchanged.  Other locales are looked up by that source string; a missing entry
falls back to the source text and never breaks a page.

Supported locales are fixed by the product specification.  Do not add more.
"""
from __future__ import annotations

import html as _html
import json
import pathlib
import re
import threading
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent
LOCALES_DIR = ROOT / "web" / "locales"
DEFAULT_LOCALE = "zh-Hant-TW"
SUPPORTED = ("zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
MESSAGE_KEYS = frozenset({"message", "detail"})

_ACCEPT_LANGUAGE = re.compile(r"^\s*([A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*)\s*(?:;\s*q=([0-9.]+))?\s*$")
# A data block, not an executable script, so the strict CSP (script-src 'self')
# needs no change: browse-side code reads it with JSON.parse.
_BOOTSTRAP = '<script type="application/json" id="ls5-i18n">{bootstrap}</script>'
_HTML_LANG = re.compile(r'(<html\b[^>]*\blang=")[^"]*(")', re.IGNORECASE)
_HEAD = re.compile(r"(<head\b[^>]*>)", re.IGNORECASE)
# One-character tiles ("文", "詞", "圖", "版", "片") are decorative glyphs: they
# stay in their source form in every locale.
_TILE = re.compile(r'(<span class="tile\b[^"]*"[^>]*>)([^<]*)(</span>)')
_TILE_MARKER = re.compile("\x00(\\d+)\x00")


class Catalog:
    """Read-only view of the locale JSON files, cached per file mtime."""

    def __init__(self, directory: pathlib.Path = LOCALES_DIR) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict[str, str]]] = {}

    def entries(self, locale: str) -> dict[str, str]:
        if locale not in SUPPORTED:
            locale = DEFAULT_LOCALE
        path = self.directory / f"{locale}.json"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {}
        with self._lock:
            cached = self._cache.get(locale)
            if cached and cached[0] == mtime:
                return cached[1]
            entries = dict(json.loads(path.read_text(encoding="utf-8"))["entries"])
            self._cache[locale] = (mtime, entries)
            return entries

    def t(self, key: str, locale: str = DEFAULT_LOCALE, **values: Any) -> str:
        """Translate by catalog key, falling back to the zh-Hant-TW value."""
        entries = self.entries(locale)
        text = entries.get(key)
        if text is None:
            text = self.entries(DEFAULT_LOCALE).get(key, key)
        return _fill(text, values)


_catalog: Catalog | None = None
_catalog_lock = threading.Lock()


def catalog() -> Catalog:
    global _catalog
    with _catalog_lock:
        if _catalog is None:
            _catalog = Catalog()
        return _catalog


def is_supported(locale: str | None) -> bool:
    return locale in SUPPORTED


# --------------------------------------------------------------------------
# Locale resolution
# --------------------------------------------------------------------------
def _match_tag(tag: str) -> str | None:
    tag = tag.strip().lower()
    if not tag:
        return None
    if tag == "*":
        return DEFAULT_LOCALE
    language, _, rest = tag.partition("-")
    if language == "zh":
        if rest.startswith("hans") or rest in {"cn", "sg", "my"}:
            return "zh-Hans"
        return "zh-Hant-TW"
    return {
        "en": "en", "pt": "pt-BR", "ja": "ja", "id": "id",
        "in": "id",  # legacy Accept-Language tag for Indonesian
        "de": "de", "ru": "ru", "fr": "fr", "ko": "ko",
    }.get(language)


def resolve_locale(setting: str | None, accept_language: str | None = None) -> tuple[str, str]:
    """Return ``(locale, source)`` where source is setting / accept-language / default."""
    if is_supported(setting):
        return setting, "setting"
    for tag, quality in _accepted(accept_language):
        matched = _match_tag(tag)
        if matched:
            return matched, "accept-language"
    return DEFAULT_LOCALE, "default"


def _accepted(header: str | None) -> list[tuple[str, float]]:
    if not header:
        return []
    ranked: list[tuple[str, float]] = []
    for part in header.split(","):
        match = _ACCEPT_LANGUAGE.match(part)
        if not match:
            continue
        try:
            quality = float(match[2]) if match[2] is not None else 1.0
        except ValueError:
            quality = 1.0
        if quality > 0:
            ranked.append((match[1], quality))
    ranked.sort(key=lambda item: -item[1])
    return ranked


# --------------------------------------------------------------------------
# Rendering helpers
# --------------------------------------------------------------------------
def _fill(text: str, values: dict[str, Any]) -> str:
    if not values:
        return text
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return str(values.get(name, match.group(0)))
    pattern = "|".join(r"\{(%s)\}" % re.escape(name) for name in values)
    return re.sub(pattern, replace, text)


def _reverse_map(locale: str, prefix: str) -> list[tuple[str, str]]:
    """Ordered (source, target) pairs for one locale, longest source first."""
    target = catalog().entries(locale)
    source = catalog().entries(DEFAULT_LOCALE)
    pairs = [
        (zh, target[key])
        for key, zh in source.items()
        if key.startswith(prefix) and key in target and target[key] != zh
    ]
    pairs.sort(key=lambda pair: -len(pair[0]))
    return pairs


def bootstrap(locale: str, setting: str | None) -> dict[str, Any]:
    return {
        "locale": locale,
        "setting": setting if is_supported(setting) else None,
        "default": DEFAULT_LOCALE,
        "supported": list(SUPPORTED),
    }


def render_index(page: str, locale: str, setting: str | None) -> str:
    """Localise the served index.html for one request.

    ``zh-Hant-TW`` keeps every source string as-is and only injects the locale
    bootstrap block.  Other locales replace each catalogued static string once
    (longest source first), update ``<html lang>`` and inject the bootstrap.
    Decorative one-character tiles are never rewritten.
    """
    if locale == DEFAULT_LOCALE:
        return _inject_bootstrap(page, locale, setting)
    rendered = _replace_once(page, _reverse_map(locale, "html."))
    rendered = _HTML_LANG.sub(lambda m: f'{m.group(1)}{locale}{m.group(2)}', rendered, count=1)
    return _inject_bootstrap(rendered, locale, setting)


def _inject_bootstrap(page: str, locale: str, setting: str | None) -> str:
    payload = json.dumps(bootstrap(locale, setting), ensure_ascii=False)
    block = _BOOTSTRAP.format(bootstrap=payload)
    if 'id="ls5-i18n"' in page:
        return page
    return _HEAD.sub(lambda m: m.group(1) + "\n  " + block, page, count=1)


def _protect_tiles(page: str) -> tuple[str, list[str]]:
    saved: list[str] = []

    def keep(match: "re.Match[str]") -> str:
        saved.append(match.group(2))
        return f"{match.group(1)}\x00{len(saved) - 1}\x00{match.group(3)}"

    return _TILE.sub(keep, page), saved


def _restore_tiles(page: str, saved: list[str]) -> str:
    return _TILE_MARKER.sub(lambda match: saved[int(match.group(1))], page)


def _replace_once(page: str, pairs: list[tuple[str, str]]) -> str:
    if not pairs:
        return page
    page, tiles = _protect_tiles(page)
    lookup = {source: target for source, target in pairs}
    # One pass so a translated value is never translated again.
    pattern = re.compile("|".join(re.escape(source) for source, _ in pairs))
    page = pattern.sub(lambda m: _html.escape(lookup[m.group(0)], quote=True), page)
    return _restore_tiles(page, tiles)


def localize_payload(payload: Any, locale: str) -> Any:
    """Translate user-facing ``message`` strings inside a JSON response."""
    if locale == DEFAULT_LOCALE or not isinstance(payload, (dict, list)):
        return payload
    pairs = _reverse_map(locale, "server.")
    if not pairs:
        return payload
    lookup = dict(pairs)

    def walk(value: Any, key: str | None) -> Any:
        if isinstance(value, dict):
            return {name: walk(item, name) for name, item in value.items()}
        if isinstance(value, list):
            return [walk(item, key) for item in value]
        if isinstance(value, str) and key in MESSAGE_KEYS:
            return lookup.get(value, value)
        return value

    return walk(payload, None)
