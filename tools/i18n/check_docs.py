#!/usr/bin/env python3
"""Check the translated release documents shipped next to the source copies.

Each supported locale keeps ``README.md``, ``INSTALL.md``, ``USAGE.md`` and
``GITHUB.md`` with the same block structure as the ``zh-Hant-TW`` source.  This
script verifies that, and that the parts a reader copies or relies on are
unchanged:

* block structure (headings, list items, paragraphs, code fences, tables),
* code fences byte-identical to the source and copy-runnable,
* inline code identical apart from the two declared placeholders,
* link targets rewritten only for the locale folder depth,
* no source-language leftovers in ``en``, no Traditional-only characters in
  ``zh-Hans``, kana present in Japanese prose, Hangul present in Korean prose,
* no CJK or fullwidth characters left in the other locales (only the
  copyright attribution may appear), Cyrillic present in Russian prose and
  absent from the Latin-script locales,
* license sentences preserved verbatim,
* no local machine paths or internal work-order identifiers,
* every relative link resolves to a file that exists in the package (the
  locale folders sit two levels below the package root, so their link targets
  start with ``../../``).

It runs in two layouts without configuration:

* installed package: ``<package>/app/tools/i18n/check_docs.py`` checks
  ``<package>/docs/`` against the ``<package>/docs/zh-Hant-TW/`` source copies;
* source tree: ``<repo>/tools/i18n/check_docs.py`` checks
  ``<repo>/development/release-docs/``.

Usage::

    python tools/i18n/check_docs.py
    python app/tools/i18n/check_docs.py --json evidence/check_docs.json

Exit code 0 means every check passed; 1 means at least one failed.
"""
from __future__ import annotations

import argparse
import datetime as _datetime
import hashlib
import json
import re
import sys
from pathlib import Path

DOCS = ("README.md", "INSTALL.md", "USAGE.md", "GITHUB.md")
SOURCE_LOCALE = "zh-Hant-TW"
DEFAULT_LOCALES = ("en", "zh-Hans", "ja", "pt-BR", "de", "ru", "fr", "id", "ko")

#: Locales written without CJK; only the copyright attribution may stay.
NON_CHINESE_LOCALES = ("en", "pt-BR", "de", "ru", "fr", "id", "ko")
#: The non-Chinese locales written in the Latin script.
LATIN_SCRIPT_LOCALES = ("en", "pt-BR", "de", "fr", "id")
#: The non-Chinese locale written in Cyrillic.
CYRILLIC_LOCALES = ("ru",)
#: The non-Chinese locale written in Hangul.
KOREAN_LOCALES = ("ko",)

#: Placeholders whose *words* follow the locale.  Everything else inside inline
#: code or fenced code must stay byte-identical to the source.
PLACEHOLDERS = {
    "<連接埠>": {
        "en": "<port>",
        "zh-Hans": "<端口>",
        "ja": "<ポート>",
        "pt-BR": "<porta>",
        "de": "<Port>",
        "ru": "<порт>",
        "fr": "<port>",
        "id": "<port>",
        "ko": "<포트>",
    },
    "<原操作 UUID>": {
        "en": "<original operation UUID>",
        "zh-Hans": "<原操作 UUID>",
        "ja": "<元の操作 UUID>",
        "pt-BR": "<UUID da operação original>",
        "de": "<UUID des ursprünglichen Vorgangs>",
        "ru": "<UUID исходной операции>",
        "fr": "<UUID de l'opération d'origine>",
        "id": "<UUID operasi asli>",
        "ko": "<원본 작업 UUID>",
    },
}

#: Names kept verbatim in a non-Chinese text (copyright attribution) plus the
#: unified product name, which stays 拍板 in every language.
CJK_WHITELIST = ("林宏達", "拍板")
COPYRIGHT = "Copyright © 2026 林宏達"

#: Blocks legitimately identical to the source in every locale (fixed names,
#: GitHub feature names, and the verbatim copyright line).
IDENTICAL_ALLOWED = {
    "ProfileREADME",
    COPYRIGHT.replace(" ", ""),
    "拍板",
    "使用拍板",
}

#: Kana and CJK code points.
CJK_RANGES = (
    (0x2E80, 0x2FFF),
    (0x3000, 0x303F),
    (0x3040, 0x30FF),
    (0x3100, 0x312F),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0xFE30, 0xFE4F),
    (0xFF00, 0xFFEF),
)
KANA_RANGES = ((0x3040, 0x309F), (0x30A0, 0x30FF))
CYRILLIC_RANGES = ((0x0400, 0x04FF), (0x0500, 0x052F))
HANGUL_RANGES = ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF))

#: Traditional-only characters that must not survive in the Simplified text.
TRAD_ONLY = set(
    "與個這說時開關據傳資產檢預設應樣種為們統樓導寫讀電動選錄過還進運達邊際標準確"
    "認執環權畫處複雜檔業樂學實專對將屆層島會條來後從復戶擔擴擬掃嚴點熱發現"
    "務請謝電腦軟顯視頻頁庫單鏡門問間題轉讓給帶將於網訊號稱賺點"
)

#: Simplified-only characters relative to Japanese orthography (heuristic).
ZH_HANS_ONLY = set(
    "这们说谁时请设认让从将导语读视频务页库软电显传据报发对给还进过为现术产单镜"
    "门问题转带网络讯赚"
)

#: Machine identifiers and internal development labels that must never reach a
#: release document.  The patterns are deliberately generic (any absolute drive
#: path instead of one developer root) so this checker does not itself carry the
#: private strings it looks for.
LEAK_PATTERNS = (
    r"[A-Za-z]:[\\/](?![\\/])",
    r"/home/[^/\s]+",
    r"/Users/[^/\s]+",
    r"\.local[\\/](?!standalone-)",
    r"\.dsh[\\/]",
    r"(?:MASTER_)?WORK_ORDER",
    r"(?:TASK_)?REGISTER",
    r"\b(?:task|ctx|msg)_[0-9a-f]{6,}\b",
    r"[A-Za-z]:[\\/]Users[\\/][^\\\s]+",  # personal profile path (generic)
)
LEAK_ALLOWED = (
    "D:\\wheelhouse",  # documented placeholder in the offline install example
    "ntsuna10@gmail.com",
)

COMMAND_PATTERNS = (
    re.compile(r"^\.\\Setup-LS5\.ps1( -Wheelhouse '[^']+')?$"),
    re.compile(r"^\.\\\.venv\\Scripts\\python\.exe -m pip check$"),
    re.compile(r"^\.\\LS5\.cmd progress --help$"),
    re.compile(r"^\$env:LS5_DATA_DIR = Join-Path \$PWD '[^']+'$"),
    re.compile(r"^& '\.\\Start Backend\.cmd' (?:--daily-monitor-only )?--port 0$"),
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_cjk(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in CJK_RANGES)


def is_kana(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in KANA_RANGES)


def is_cyrillic(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in CYRILLIC_RANGES)


def is_hangul(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in HANGUL_RANGES)


def split_blocks(text: str) -> list[dict]:
    """Return the document as an ordered list of block descriptors."""
    lines = text.split("\n")
    blocks: list[dict] = []
    i, total = 0, len(lines)
    while i < total:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        stripped = line.lstrip()
        if stripped.startswith("```"):
            info = stripped[3:].strip()
            body: list[str] = []
            i += 1
            while i < total and not lines[i].lstrip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1  # closing fence
            blocks.append({"kind": "code", "info": info, "body": body, "line": i - len(body)})
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            blocks.append(
                {"kind": "h", "level": len(heading.group(1)), "text": heading.group(2), "line": i + 1}
            )
            i += 1
            continue
        if stripped.startswith("|"):
            rows: list[str] = []
            first = i + 1
            while i < total and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            blocks.append({"kind": "table", "rows": rows, "line": first})
            continue
        item = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", line)
        if item:
            ordered = bool(re.match(r"^\s*\d", line))
            items: list[str] = []
            first = i + 1
            while i < total and lines[i].strip():
                is_item = bool(re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", lines[i]))
                if is_item and bool(re.match(r"^\s*\d", lines[i])) != ordered:
                    break
                if not is_item and re.match(r"^(#{1,6})\s", lines[i]):
                    break
                if not is_item and lines[i].lstrip().startswith("```"):
                    break
                items.append(lines[i])
                i += 1
            blocks.append(
                {"kind": "list", "ordered": ordered, "items": items, "text": "\n".join(items), "line": first}
            )
            continue
        para: list[str] = []
        first = i + 1
        while i < total and lines[i].strip():
            current = lines[i]
            if re.match(r"^(#{1,6})\s", current):
                break
            if current.lstrip().startswith("```") or current.lstrip().startswith("|"):
                break
            if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", current):
                break
            para.append(current)
            i += 1
        blocks.append({"kind": "para", "text": "\n".join(para), "line": first})
    return blocks


def signature(blocks: list[dict]) -> list[str]:
    result = []
    for block in blocks:
        if block["kind"] == "h":
            result.append(f"h{block['level']}")
        elif block["kind"] == "list":
            result.append("ol" if block["ordered"] else "ul")
        else:
            result.append(block["kind"])
    return result


def inline_code(text: str) -> list[str]:
    return re.findall(r"`([^`\n]+)`", text)


def link_targets(text: str) -> list[str]:
    return re.findall(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", text)


def bold_spans(text: str) -> int:
    return len(re.findall(r"\*\*[^*\n]+\*\*", text))


def line_of(text: str, needle: str) -> int:
    for number, line in enumerate(text.split("\n"), 1):
        if needle in line:
            return number
    return 0


class Checker:
    def __init__(self, docs_dir: Path, locales: tuple[str, ...], source_dir: Path | None = None) -> None:
        self.docs_dir = docs_dir
        self.locales = locales
        self.source_dir = source_dir or docs_dir
        self.results: list[dict] = []
        self.files: dict[str, dict] = {}
        self.texts: dict[str, dict[str, str]] = {}
        # Only the installed-package layout keeps the source documents inside
        # docs/zh-Hant-TW/, so their relative links can be resolved as shipped.
        self.check_targets = (self.docs_dir / SOURCE_LOCALE).resolve() == self.source_dir.resolve()
        # Locale folders sit one level below the source documents in the source
        # tree (development/release-docs/<locale>/) and two levels below in the
        # installed package (<package>/docs/<locale>/).
        self.link_prefix = "../../" if self.check_targets else "../"

    # -- reporting ---------------------------------------------------------
    def record(self, ok: bool, check: str, detail: str) -> None:
        self.results.append({"check": check, "status": "pass" if ok else "fail", "detail": detail})

    def fail(self, check: str, detail: str) -> None:
        self.record(False, check, detail)

    def ok(self, check: str, detail: str = "") -> None:
        self.record(True, check, detail)

    # -- loading -----------------------------------------------------------
    def load(self, locale: str, doc: str) -> str | None:
        if locale == SOURCE_LOCALE:
            path = self.source_dir / doc
        else:
            path = self.docs_dir / locale / doc
        if not path.is_file():
            self.fail(f"missing.{locale}.{doc}", f"missing file: {path}")
            return None
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            self.fail(f"encoding.{locale}.{doc}", f"{path} starts with a UTF-8 BOM")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            self.fail(f"encoding.{locale}.{doc}", f"{path} is not valid UTF-8: {error}")
            return None
        if not text.endswith("\n") or text.endswith("\n\n"):
            self.fail(f"newlines.{locale}.{doc}", f"{path} must end with exactly one newline")
        style = "LF"
        if "\r\n" in text:
            style = "CRLF"
        elif "\r" in text:
            style = "CR"
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.files.setdefault(locale, {})[doc] = {
            "path": str(path),
            "sha256": sha256(path),
            "bytes": len(raw),
            "line_endings": style,
        }
        self.texts.setdefault(locale, {})[doc] = text
        return text

    # -- structure ---------------------------------------------------------
    @staticmethod
    def localize_inline(span: str, locale: str) -> str:
        """Apply the declared placeholder substitutions inside one code span."""
        result = span
        for source_text, translations in PLACEHOLDERS.items():
            result = result.replace(source_text, translations.get(locale, source_text))
        return result

    def check_structure(self, locale: str, doc: str, source: str, target: str) -> None:
        src_blocks = split_blocks(source)
        dst_blocks = split_blocks(target)
        src_sig, dst_sig = signature(src_blocks), signature(dst_blocks)
        self.record(
            src_sig == dst_sig,
            f"structure.{locale}.{doc}",
            f"block shape: source {src_sig} / {locale} {dst_sig}",
        )
        if src_sig != dst_sig:
            return
        src_items = [len(b["items"]) for b in src_blocks if b["kind"] == "list"]
        dst_items = [len(b["items"]) for b in dst_blocks if b["kind"] == "list"]
        self.record(
            src_items == dst_items,
            f"list-items.{locale}.{doc}",
            f"list item counts: source {src_items} / {locale} {dst_items}",
        )
        src_fences = [(b["info"], b["body"]) for b in src_blocks if b["kind"] == "code"]
        dst_fences = [(b["info"], b["body"]) for b in dst_blocks if b["kind"] == "code"]
        self.record(
            src_fences == dst_fences,
            f"code-fences.{locale}.{doc}",
            f"{len(src_fences)} fence(s) compared byte-for-byte",
        )
        src_code = inline_code(source)
        expected = [self.localize_inline(span, locale) for span in src_code]
        actual = inline_code(target)
        self.record(
            expected == actual,
            f"inline-code.{locale}.{doc}",
            f"{len(expected)} span(s); mismatches: "
            f"{[ (a, b) for a, b in zip(expected, actual) if a != b][:6]}",
        )
        src_links = link_targets(source)
        expected_links = []
        for target_link in src_links:
            if target_link in DOCS or re.match(r"^(https?:|mailto:|#)", target_link):
                expected_links.append(target_link)
            elif target_link.startswith("../"):
                # package layout: the source copies already use the package depth
                expected_links.append(target_link)
            else:
                expected_links.append(self.link_prefix + target_link)
        actual_links = link_targets(target)
        self.record(
            expected_links == actual_links,
            f"links.{locale}.{doc}",
            f"{len(expected_links)} link(s); expected {expected_links} / got {actual_links}",
        )
        self.record(
            bold_spans(source) == bold_spans(target),
            f"emphasis.{locale}.{doc}",
            f"bold spans: source {bold_spans(source)} / {locale} {bold_spans(target)}",
        )

    # -- link targets exist -------------------------------------------------
    def check_link_targets(self, locale: str, doc: str, text: str, base_dir: Path) -> None:
        """Every relative link in the shipped document must resolve to a file."""
        broken: list[str] = []
        for target in link_targets(text):
            if re.match(r"^(https?:|mailto:|#)", target) or target.startswith("/"):
                continue
            resolved = (base_dir / target).resolve()
            if not resolved.is_file():
                broken.append(f"{target} -> {resolved}")
        self.record(
            not broken,
            f"link-targets.{locale}.{doc}",
            f"{len(link_targets(text))} relative link(s) resolve"
            if not broken
            else "unresolved: " + "; ".join(broken),
        )

    # -- copy-runnable commands -------------------------------------------
    def check_commands(self, locale: str, doc: str, text: str) -> None:
        for block in split_blocks(text):
            if block["kind"] != "code":
                continue
            for command in (line for line in block["body"] if line.strip()):
                self.record(
                    any(pattern.match(command.strip()) for pattern in COMMAND_PATTERNS),
                    f"command.{locale}.{doc}",
                    f"runnable as-is: {command.strip()!r}",
                )

    # -- no paste-through --------------------------------------------------
    def check_untranslated(self, locale: str, doc: str, source: str, target: str) -> None:
        """No paragraph, list or heading may be left identical to the source."""
        def comparable(blocks: list[dict]) -> list[str]:
            return [
                re.sub(r"\s+", "", block["text"])
                for block in blocks
                if block["kind"] in ("para", "h", "list") and block["text"].strip()
            ]

        source_blocks = comparable(split_blocks(source))
        target_blocks = comparable(split_blocks(target))
        if len(source_blocks) != len(target_blocks):
            self.fail(f"untranslated.{locale}.{doc}", "block count changed; see structure check")
            return
        identical = [
            source_text[:40]
            for source_text, target_text in zip(source_blocks, target_blocks)
            if source_text == target_text and source_text not in IDENTICAL_ALLOWED
        ]
        self.record(
            not identical,
            f"untranslated.{locale}.{doc}",
            "no block left in the source language"
            if not identical
            else f"identical to source: {identical}",
        )

    # -- language hygiene --------------------------------------------------
    def check_language(self, locale: str, doc: str, text: str) -> None:
        if locale in NON_CHINESE_LOCALES:
            body = text
            for token in CJK_WHITELIST:
                body = body.replace(token, "")
            for needle in LEAK_ALLOWED:
                body = body.replace(needle, "")
            offenders = sorted({ch for ch in body if is_cjk(ch)})
            self.record(
                not offenders,
                f"cjk.{locale}.{doc}",
                "no CJK outside the whitelist"
                if not offenders
                else "CJK outside whitelist: " + " ".join(f"{ch}(U+{ord(ch):04X})" for ch in offenders),
            )
            if locale in LATIN_SCRIPT_LOCALES:
                cyrillic = sorted({ch for ch in body if is_cyrillic(ch)})
                self.record(
                    not cyrillic,
                    f"script.{locale}.{doc}",
                    "no Cyrillic in a Latin-script locale"
                    if not cyrillic
                    else "Cyrillic characters: " + " ".join(cyrillic),
                )
            elif locale in CYRILLIC_LOCALES:
                prose = [
                    block
                    for block in split_blocks(text)
                    if block["kind"] in ("para", "list") and len(re.sub(r"\s", "", block["text"])) >= 20
                ]
                no_cyrillic = [
                    block["text"][:40] for block in prose if not any(is_cyrillic(ch) for ch in block["text"])
                ]
                self.record(
                    not no_cyrillic,
                    f"script.{locale}.{doc}",
                    f"{len(prose)} prose block(s) contain Cyrillic"
                    if not no_cyrillic
                    else f"prose without Cyrillic: {no_cyrillic}",
                )
            elif locale in KOREAN_LOCALES:
                prose = [
                    block
                    for block in split_blocks(text)
                    if block["kind"] in ("para", "list") and len(re.sub(r"\s", "", block["text"])) >= 20
                ]
                no_hangul = [
                    block["text"][:40] for block in prose if not any(is_hangul(ch) for ch in block["text"])
                ]
                self.record(
                    not no_hangul,
                    f"script.{locale}.{doc}",
                    f"{len(prose)} prose block(s) contain Hangul"
                    if not no_hangul
                    else f"prose without Hangul: {no_hangul}",
                )
        elif locale == "zh-Hans":
            body = text.replace(COPYRIGHT, "")
            traditional = sorted({ch for ch in body if ch in TRAD_ONLY})
            self.record(
                not traditional,
                f"traditional.{locale}.{doc}",
                "no Traditional-only characters"
                if not traditional
                else "Traditional-only characters: " + " ".join(traditional),
            )
            kana = sorted({ch for ch in body if is_kana(ch)})
            self.record(not kana, f"kana.{locale}.{doc}", f"kana: {kana}")
        elif locale == "ja":
            blocks = split_blocks(text)
            prose = [
                block
                for block in blocks
                if block["kind"] in ("para", "list") and len(re.sub(r"\s", "", block["text"])) >= 20
            ]
            no_kana = [block["text"][:40] for block in prose if not any(is_kana(ch) for ch in block["text"])]
            self.record(
                not no_kana,
                f"kana.{locale}.{doc}",
                f"{len(prose)} prose block(s) contain kana"
                if not no_kana
                else f"prose without kana: {no_kana}",
            )
            simplified = sorted({ch for ch in text if ch in ZH_HANS_ONLY})
            self.record(
                not simplified,
                f"source-characters.{locale}.{doc}",
                "no Simplified-only characters"
                if not simplified
                else "Simplified-only characters: " + " ".join(simplified),
            )
            curvy = sorted({ch for ch in text if ch in "“”"})
            self.record(
                not curvy,
                f"quotes.{locale}.{doc}",
                "no Chinese-style curly quotes (Japanese uses 「」)"
                if not curvy
                else f"curly quotes: {curvy}",
            )
        self.check_leaks(locale, doc, text)

    def check_leaks(self, locale: str, doc: str, text: str) -> None:
        body = text
        for allowed in LEAK_ALLOWED:
            body = body.replace(allowed, "")
        hits = []
        for pattern in LEAK_PATTERNS:
            for match in re.finditer(pattern, body):
                hits.append(f"{pattern!r} at line {line_of(body, match.group(0))}: {match.group(0)!r}")
        self.record(not hits, f"leak.{locale}.{doc}", "; ".join(hits) if hits else "no machine paths or internal IDs")

    # -- license preservation ---------------------------------------------
    def check_license(self, locale: str, doc: str, text: str) -> None:
        if doc != "README.md":
            return
        lines = [line.strip() for line in text.split("\n")]
        self.record(
            any(line == COPYRIGHT for line in lines),
            f"copyright.{locale}.{doc}",
            "copyright line preserved verbatim",
        )
        self.record(
            "GNU GPL-3.0-only" in text,
            f"gpl.{locale}.{doc}",
            "GPL-3.0-only identifier present",
        )
        self.record(
            "LoRA" in text,
            f"third-party.{locale}.{doc}",
            "LoRA token unchanged (third-party term)",
        )

    # -- run ---------------------------------------------------------------
    def run(self) -> int:
        if not self.docs_dir.is_dir():
            self.fail("docs-dir", f"missing directory: {self.docs_dir}")
            return 1
        sources: dict[str, str] = {}
        for doc in DOCS:
            text = self.load(SOURCE_LOCALE, doc)
            if text is None:
                return 1
            sources[doc] = text
        for locale in self.locales:
            for doc in DOCS:
                target = self.load(locale, doc)
                if target is None:
                    continue
                self.check_structure(locale, doc, sources[doc], target)
                self.check_untranslated(locale, doc, sources[doc], target)
                self.check_commands(locale, doc, target)
                self.check_language(locale, doc, target)
                self.check_license(locale, doc, target)
        if self.check_targets:
            for doc in DOCS:
                self.check_link_targets(SOURCE_LOCALE, doc, sources[doc], self.source_dir)
            for locale in self.locales:
                for doc, text in self.texts.get(locale, {}).items():
                    self.check_link_targets(locale, doc, text, self.docs_dir / locale)
        return 0


def default_layout() -> tuple[Path, Path]:
    """Return (docs_dir, source_dir) for the installed package or the source tree."""
    root = Path(__file__).resolve().parents[2]
    # Installed package layouts: <package>/app/... (rc.5) and
    # <package>/versions/<build-id>/app/... (current install-root layout).
    # Walk up until the package docs directory is found.
    candidate = root
    for _ in range(4):
        candidate = candidate.parent
        if (candidate / "docs" / SOURCE_LOCALE).is_dir():
            return candidate / "docs", candidate / "docs" / SOURCE_LOCALE
    docs = root / "development" / "release-docs"
    return docs, docs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_docs, default_source = default_layout()
    parser.add_argument(
        "--docs-dir",
        type=Path,
        default=default_docs,
        help=f"release documents directory (default: {default_docs})",
    )
    parser.add_argument(
        "--locales",
        nargs="+",
        default=list(DEFAULT_LOCALES),
        help=f"locales to check (default: {' '.join(DEFAULT_LOCALES)})",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=default_source,
        help="directory holding the zh-Hant-TW source documents (default: detected layout)",
    )
    parser.add_argument("--json", type=Path, help="write the full report as JSON")
    parser.add_argument("--quiet", action="store_true", help="print only the summary")
    args = parser.parse_args(argv)

    docs_dir = args.docs_dir.resolve()
    source_dir = args.source_dir.resolve() if args.source_dir else docs_dir
    checker = Checker(docs_dir, tuple(args.locales), source_dir)
    status = checker.run()
    failures = [result for result in checker.results if result["status"] == "fail"]
    report = {
        "generated_at": _datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "docs_dir": str(docs_dir),
        "source_dir": str(source_dir),
        "source_locale": SOURCE_LOCALE,
        "locales": list(args.locales),
        "source_files": [
            {"name": doc, "sha256": sha256(source_dir / doc)} for doc in DOCS if (source_dir / doc).is_file()
        ],
        "files": checker.files,
        "summary": {
            "checks": len(checker.results),
            "pass": len(checker.results) - len(failures),
            "fail": len(failures),
        },
        "results": checker.results,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text + "\n", encoding="utf-8")
    if not args.quiet:
        for result in checker.results:
            if result["status"] == "fail":
                print(f"FAIL {result['check']}: {result['detail']}")
        if failures:
            print()
    summary = report["summary"]
    print(
        f"release-docs: {summary['pass']} passed, {summary['fail']} failed "
        f"({summary['checks']} checks, locales: {', '.join(args.locales)})"
    )
    if status == 1 or failures:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
