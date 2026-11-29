"""Extract the user-visible string catalog for 拍板 (十語 i18n).

Scope (the source of truth for translatable text):
  * web/index.html   – static text nodes and user-visible attributes
  * web/*.js         – string literals and template literals with CJK text
  * studio.py        – Python string literals with CJK text (docstrings excluded)

The tool writes ``web/locales/<locale>.json`` for the default locale
(``zh-Hant-TW``) and prints a per-file/key summary.  It is deterministic: keys
are ``<namespace>.<sequence>`` in source order, so re-running it after UI edits
produces a clean diff that ``--check`` can compare against the committed file.

Only text a person can read is catalogued: comments, log calls, docstrings,
identifiers, status codes and CSS selectors are skipped.  Template literals
keep their interpolations as ``{v1}``, ``{v2}`` placeholders so the renderer
(server or browser) can rebuild the sentence around live values.

Usage (from the repository root):
    python tools/i18n/extract.py                 # write zh-Hant-TW.json
    python tools/i18n/extract.py --check         # fail if the catalog drifted
    python tools/i18n/extract.py --inventory out.json
"""
from __future__ import annotations

import argparse
import ast
import html
import json
import pathlib
import re
import sys
from dataclasses import dataclass
from html.parser import HTMLParser

ROOT = pathlib.Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
LOCALES = WEB / "locales"
DEFAULT_LOCALE = "zh-Hant-TW"
#: Unified product display name; the only string allowed to repeat as a
#: catalog value (page title and masthead wordmark both read 拍板).
PRODUCT_NAME = "拍板"

# Han ideographs and kana.  Punctuation-only strings (separators such as "・")
# are not user sentences and stay out of the catalog.
CJK_TEXT = re.compile(r"[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
BLOCK_TAGS = {"section", "nav", "header", "footer", "main", "aside", "dialog", "form", "table"}
# Attributes that are read by a person (screen readers included).
VISIBLE_ATTRS = {"title", "placeholder", "aria-label", "alt", "aria-description"}


@dataclass
class Entry:
    key: str
    source: str
    file: str
    line: int
    kind: str


def _slug(value: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z]+", "-", value.strip()).strip("-").lower()
    return slug or "page"


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------
class _HtmlScanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[tuple[str, str, str]] = []  # tag, id, class
        self.skip_depth = 0
        self.entries: list[tuple[str, str, str, int]] = []  # ns, source, kind, line

    def _namespace(self) -> str:
        for tag, ident, cls in reversed(self.stack):
            if ident:
                return _slug(ident)
        for tag, ident, cls in reversed(self.stack):
            if tag in BLOCK_TAGS:
                return _slug(cls.split()[0] if cls else tag)
        return _slug(self.stack[-1][0]) if self.stack else "page"

    def handle_starttag(self, tag, attrs):
        line = self.getpos()[0]
        ident = cls = ""
        for name, value in attrs:
            if name == "id":
                ident = value or ""
            elif name == "class":
                cls = value or ""
            elif name in VISIBLE_ATTRS and value and CJK_TEXT.search(value):
                self.entries.append((self._namespace(), value, f"attr:{name}", line))
        if tag in {"script", "style", "template"}:
            self.skip_depth += 1
        self.stack.append((tag, ident, cls))

    def handle_startendtag(self, tag, attrs):
        line = self.getpos()[0]
        for name, value in attrs:
            if name in VISIBLE_ATTRS and value and CJK_TEXT.search(value):
                self.entries.append((self._namespace(), value, f"attr:{name}", line))

    def handle_endtag(self, tag):
        if tag in {"script", "style", "template"} and self.skip_depth:
            self.skip_depth -= 1
        while self.stack:
            if self.stack.pop()[0] == tag:
                break

    def handle_data(self, data):
        if self.skip_depth or not CJK_TEXT.search(data):
            return
        stripped = data.strip()
        if not stripped:
            return
        self.entries.append((self._namespace(), stripped, "text", self.getpos()[0]))


def extract_html() -> list[Entry]:
    path = WEB / "index.html"
    text = path.read_text(encoding="utf-8")
    scanner = _HtmlScanner()
    scanner.feed(text)
    scanner.close()
    out: list[Entry] = []
    seen: set[str] = set()
    counters: dict[str, int] = {}
    for raw_ns, source, kind, line in scanner.entries:
        source = html.unescape(source)
        # The unified product name is the one value allowed to appear more than
        # once (page title and masthead wordmark both read 拍板); every other
        # repeated string keeps its original single-key contract.
        if source in seen and source != PRODUCT_NAME:
            continue
        counters[raw_ns] = counters.get(raw_ns, 0) + 1
        key = f"html.{raw_ns}.{counters[raw_ns]:03d}"
        seen.add(source)
        if source not in text:
            raise SystemExit(f"extract: source not found verbatim in index.html: {source!r}")
        out.append(Entry(key, source, "web/index.html", line, kind))
    return out


# --------------------------------------------------------------------------
# JavaScript
# --------------------------------------------------------------------------
_JS_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _decode_js_string(raw: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch != "\\" or i + 1 >= len(raw):
            out.append(ch)
            i += 1
            continue
        nxt = raw[i + 1]
        if nxt in _JS_SIMPLE:
            out.append(_JS_SIMPLE[nxt])
            i += 2
        elif nxt == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", raw[i + 2:i + 4] or ""):
            out.append(chr(int(raw[i + 2:i + 4], 16)))
            i += 4
        elif nxt == "u" and raw[i + 2:i + 3] == "{":
            end = raw.find("}", i + 3)
            if end == -1:
                raise ValueError(raw)
            out.append(chr(int(raw[i + 3:end], 16)))
            i = end + 1
        elif nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", raw[i + 2:i + 6] or ""):
            out.append(chr(int(raw[i + 2:i + 6], 16)))
            i += 6
        elif nxt == "\n":
            i += 2
        else:
            out.append(nxt)
            i += 2
    return "".join(out)


def scan_js(text: str, file: str, line_offset: int = 0) -> list[Entry]:
    """Tokenize just enough JavaScript to separate comments / strings / regex."""
    entries: list[Entry] = []
    i, n = 0, len(text)
    line = 1 + line_offset
    prev = ""  # previous significant character, for regex detection

    def emit(value: str, start_line: int, kind: str) -> None:
        if CJK_TEXT.search(value):
            entries.append(Entry("", value, file, start_line, kind))

    while i < n:
        ch = text[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch in " \t\r":
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            segment = text[i:] if end == -1 else text[i:end + 2]
            line += segment.count("\n")
            i = n if end == -1 else end + 2
            continue
        if ch in "'\"":
            start = i + 1
            j = start
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == ch:
                    break
                if text[j] == "\n":
                    raise SystemExit(f"extract: unterminated string in {file}:{line}")
                j += 1
            emit(_decode_js_string(text[start:j]), line, "string")
            line += text[i:j + 1].count("\n")
            i = j + 1
            prev = ch
            continue
        if ch == "`":
            start_line = line
            parts: list[str] = []
            placeholders = 0
            j = i + 1
            chunk: list[str] = []
            while j < n:
                cj = text[j]
                if cj == "\\":
                    chunk.append(text[j:j + 2])
                    j += 2
                    continue
                if cj == "`":
                    break
                if text.startswith("${", j):
                    parts.append(_decode_js_string("".join(chunk)))
                    chunk = []
                    placeholders += 1
                    parts.append(f"{{v{placeholders}}}")
                    depth = 1
                    expr_start = j + 2
                    j += 2
                    while j < n and depth:
                        cc = text[j]
                        if cc in "'\"`":
                            quote = cc
                            j += 1
                            while j < n:
                                if text[j] == "\\":
                                    j += 2
                                    continue
                                if text[j] == quote:
                                    j += 1
                                    break
                                j += 1
                            continue
                        if cc == "{":
                            depth += 1
                        elif cc == "}":
                            depth -= 1
                        j += 1
                    # Nested literals inside the interpolation can be display text
                    # themselves (ternaries, .join(), map callbacks).
                    expr = text[expr_start:j - 1]
                    entries.extend(scan_js(expr, file, start_line + text.count("\n", i, expr_start) - 1))
                    continue
                chunk.append(cj)
                j += 1
            parts.append(_decode_js_string("".join(chunk)))
            emit("".join(parts), start_line, "template")
            line += text[i:j + 1].count("\n")
            i = j + 1
            prev = "`"
            continue
        if ch == "/":
            if prev == "" or prev in "(,=:[!&|?{};+-*%~^<>":
                j = i + 1
                in_class = False
                while j < n:
                    cj = text[j]
                    if cj == "\\":
                        j += 2
                        continue
                    if cj == "[":
                        in_class = True
                    elif cj == "]":
                        in_class = False
                    elif cj == "/" and not in_class:
                        break
                    elif cj == "\n":
                        break
                    j += 1
                i = j + 1
                prev = "r"
                continue
            i += 1
            prev = "/"
            continue
        prev = ch
        i += 1
    return entries


def extract_js(path: pathlib.Path) -> list[Entry]:
    text = path.read_text(encoding="utf-8")
    module = path.stem
    out: list[Entry] = []
    seen: set[str] = set()
    counter = 0
    for entry in scan_js(text, f"web/{path.name}"):
        if entry.source in seen:
            continue
        counter += 1
        entry.key = f"js.{module}.{counter:03d}"
        seen.add(entry.source)
        out.append(entry)
    return out


# --------------------------------------------------------------------------
# Python
# --------------------------------------------------------------------------
def extract_python(path: pathlib.Path) -> list[Entry]:
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    # Readable names for module-level message tables: DISPATCH_MESSAGES -> server.dispatch.<code>
    named: dict[int, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Dict):
            table = node.targets[0].id.lower().removesuffix("_messages").removesuffix("_message")
            for key, value in zip(node.value.keys, node.value.values):
                if isinstance(key, ast.Constant) and isinstance(value, ast.Constant) \
                        and isinstance(value.value, str) and CJK_TEXT.search(value.value):
                    named[id(value)] = f"server.{_slug(table)}.{_slug(key.value)}"

    parents: dict[int, str] = {}

    def walk(node: ast.AST, func: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            parents[id(child)] = name
            walk(child, name)

    walk(tree, "<module>")

    entries: list[Entry] = []
    seen: set[str] = set()
    counters: dict[str, int] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings or not CJK_TEXT.search(node.value) or node.value in seen:
            continue
        seen.add(node.value)
        if id(node) in named:
            key = named[id(node)]
        else:
            ns = parents.get(id(node), "<module>")
            ns = "messages" if ns == "<module>" else _slug(ns)
            counters[ns] = counters.get(ns, 0) + 1
            key = f"server.{ns}.{counters[ns]:03d}"
        entries.append(Entry(key, node.value, "studio.py", node.lineno, "string"))
    entries.sort(key=lambda entry: entry.line)
    return entries


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------
# Infrastructure UI that lives in web/locales/*.js (which is not scanned, so the
# native language names in that folder never enter the catalog), plus the plugin
# settings labels that web/plugins.js maps from known schema keys so the module
# carries no hardcoded source text.
MANUAL_ENTRIES = (
    ("ui.language", "介面語言"),
    ("ui.auto", "自動（依瀏覽器語言）"),
    ("ui.save_failed", "無法儲存語言設定，請稍後再試。"),
    ("plugin.setting.quality", "品質"),
    ("plugin.setting.engine_path", "引擎路徑"),
    ("plugin.setting.model_path", "模型路徑"),
    ("plugin.setting.root_path", "根目錄"),
    ("plugin.setting.python_path", "Python 路徑"),
    ("plugin.setting.claude_path", "Claude CLI 路徑"),
    ("plugin.setting.agy_path", "Antigravity CLI 路徑"),
    ("plugin.setting.codex_path", "Codex CLI 路徑"),
    ("plugin.setting.timeout_s", "逾時秒數"),
    ("plugin.setting.max_stdout_chars", "輸出字元上限"),
    ("plugin.setting.language", "語言"),
    ("plugin.setting.n_ctx", "上下文長度"),
    ("plugin.setting.n_gpu_layers", "GPU 層數"),
    ("plugin.setting.threads", "執行緒數"),
    ("plugin.setting.port", "連接埠"),
    ("plugin.setting.idle_seconds", "閒置秒數"),
    ("plugin.setting.engine", "引擎"),
    ("plugin.setting.resolution", "解析度"),
    ("plugin.setting.samples", "取樣次數"),
    ("plugin.setting.model", "模型"),
    ("plugin.setting.style", "風格"),
    ("plugin.setting.host", "主機"),
    ("plugin.setting.startup_timeout_s", "啟動逾時秒數"),
    ("plugin.setting.fps", "影格率"),
    ("plugin.setting.shots", "鏡頭數"),
    ("plugin.setting.device", "裝置"),
    ("plugin.setting.timesteps", "時間步數"),
    ("plugin.setting.steps", "步數"),
    ("plugin.setting.seed", "隨機種子"),
    ("plugin.setting.cfg", "CFG 強度"),
)


def build() -> list[Entry]:
    entries: list[Entry] = []
    entries.extend(extract_html())
    for path in sorted(WEB.glob("*.js")):
        entries.extend(extract_js(path))
    entries.extend(extract_python(ROOT / "studio.py"))
    for key, source in MANUAL_ENTRIES:
        entries.append(Entry(key, source, "web/locales", 0, "manual"))
    return entries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract the 拍板 locale catalog.")
    parser.add_argument("--check", action="store_true", help="fail when the committed catalog drifted")
    parser.add_argument("--inventory", type=pathlib.Path, help="write the extraction inventory here")
    parser.add_argument("--locale", default=DEFAULT_LOCALE)
    args = parser.parse_args(argv)

    entries = build()
    keys = [entry.key for entry in entries]
    if len(keys) != len(set(keys)):
        raise SystemExit("extract: duplicate keys generated")
    if args.inventory:
        args.inventory.parent.mkdir(parents=True, exist_ok=True)
        args.inventory.write_text(json.dumps(
            {"count": len(entries),
             "entries": [{"key": e.key, "source": e.source, "file": e.file,
                          "line": e.line, "kind": e.kind} for e in entries]},
            ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    target = LOCALES / f"{args.locale}.json"
    payload = {
        "locale": args.locale,
        "status": "complete",
        "source_locale": True,
        "keys": len(entries),
        "entries": {entry.key: entry.source for entry in entries},
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if not target.exists() or target.read_text(encoding="utf-8") != rendered:
            print(f"extract: {target} is out of date; run python tools/i18n/extract.py", file=sys.stderr)
            return 1
        print(f"extract: {target} matches the sources ({len(entries)} keys)")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    by_file: dict[str, int] = {}
    for entry in entries:
        by_file[entry.file] = by_file.get(entry.file, 0) + 1
    for name, count in sorted(by_file.items(), key=lambda kv: -kv[1]):
        print(f"{name:24s} {count:5d}")
    print(f"{'TOTAL':24s} {len(entries):5d}  -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
