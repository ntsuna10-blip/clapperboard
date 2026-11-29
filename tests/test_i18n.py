"""Ten-language support for 拍板 (zh-Hant-TW, en, zh-Hans, pt-BR, ja, id, de, ru, fr, ko).

Covers the catalog contract (parity, placeholders, script-aware leak), the
source-locale no-op, Accept-Language resolution, the served HTML, and the
persisted ``language`` setting with its GET/PUT entry.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import i18n
from receipts import Receipts
from studio import StudioServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "i18n"))
import check as i18n_check  # noqa: E402

LOCALES = ("zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
COMPLETE = ("en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
SKELETON = ()
NON_CHINESE = ("en", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
CJK = re.compile(r"[\u2e80-\u2fff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")
BOOTSTRAP = re.compile(r'<script type="application/json" id="ls5-i18n">(.*?)</script>', re.S)


def catalog(locale: str) -> dict:
    return json.loads((ROOT / "web" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))


def http(origin: str, path: str, *, method: str = "GET", payload=None,
         accept_language: str | None = None) -> tuple[int, dict, bytes]:
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Origin": origin}
    if accept_language:
        headers["Accept-Language"] = accept_language
    request = urllib.request.Request(origin + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def test_catalog_parity_placeholders_and_leak() -> None:
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "tools/i18n/check.py"],
                            cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    source = catalog("zh-Hant-TW")
    assert source["source_locale"] is True
    keys = list(source["entries"])
    assert len(keys) > 1200
    for locale in LOCALES:
        payload = catalog(locale)
        assert list(payload["entries"]) == keys, f"{locale}: key set/order differs"
        assert payload["keys"] == len(keys)
    assert catalog("en")["status"] == "complete"
    for locale in COMPLETE:
        assert catalog(locale)["status"] == "complete", locale
    for locale in SKELETON:
        assert catalog(locale)["status"] == "skeleton", locale
    for locale in LOCALES[1:]:
        leaked = [key for key, value in catalog(locale)["entries"].items()
                  if i18n_check.leak_violations(locale, value)]
        assert not leaked, f"{locale}: script leak: {leaked[:5]}"


def test_extract_matches_sources() -> None:
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "tools/i18n/extract.py", "--check"],
                            cwd=ROOT, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr


def test_client_loader() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run([node, "tools/i18n/check_client.mjs"], cwd=ROOT,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("header,expected,source", [
    ("zh-TW", "zh-Hant-TW", "accept-language"),
    ("zh-Hant", "zh-Hant-TW", "accept-language"),
    ("zh-HK", "zh-Hant-TW", "accept-language"),
    ("zh-CN", "zh-Hans", "accept-language"),
    ("zh-Hans-CN", "zh-Hans", "accept-language"),
    ("en-US,en;q=0.9", "en", "accept-language"),
    ("pt-PT", "pt-BR", "accept-language"),
    ("pt-BR", "pt-BR", "accept-language"),
    ("ja-JP", "ja", "accept-language"),
    ("id-ID", "id", "accept-language"),
    ("de-DE", "de", "accept-language"),
    ("ru-RU", "ru", "accept-language"),
    ("fr-FR", "fr", "accept-language"),
    ("ko-KR", "ko", "accept-language"),
    ("th-TH,xx;q=0.5", "zh-Hant-TW", "default"),
    ("", "zh-Hant-TW", "default"),
    (None, "zh-Hant-TW", "default"),
])
def test_accept_language_resolution(header: str | None, expected: str, source: str) -> None:
    assert i18n.resolve_locale(None, header) == (expected, source)


def test_saved_setting_wins_over_header() -> None:
    assert i18n.resolve_locale("de", "ja-JP") == ("de", "setting")
    assert i18n.resolve_locale("not-a-locale", "ja-JP") == ("ja", "accept-language")
    assert i18n.resolve_locale("not-a-locale", "zz") == ("zh-Hant-TW", "default")


def test_source_locale_render_is_untouched_apart_from_bootstrap() -> None:
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    rendered = i18n.render_index(page, "zh-Hant-TW", None)
    assert BOOTSTRAP.search(rendered)
    without = re.sub(r'\n  <script type="application/json" id="ls5-i18n">.*?</script>',
                     "", rendered, count=1, flags=re.S)
    assert without == page
    assert json.loads(BOOTSTRAP.search(rendered).group(1))["locale"] == "zh-Hant-TW"


def test_english_render_translates_static_ui() -> None:
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    rendered = i18n.render_index(page, "en", None)
    assert '<html lang="en"' in rendered
    assert "<title>拍板</title>" in rendered
    assert "Single-shot Studio" in rendered
    assert "Production queue" in rendered
    assert json.loads(BOOTSTRAP.search(rendered).group(1))["locale"] == "en"
    # The product name is 拍板 in every language; the decorative one-character
    # tiles may keep their CJK text. Nothing else may stay Chinese here.
    leftovers = [char for char in re.findall(r"[\u3400-\u9fff]", rendered) if char not in "拍板"]
    assert len(leftovers) <= 8, leftovers
    tiles = re.findall(r'<span class="tile[^"]*"[^>]*>([^<]*)</span>', rendered)
    assert tiles and all(CJK.search(tile) for tile in tiles)


def test_localize_payload_only_touches_message_values() -> None:
    payload = {"message": "找不到此頁。", "title": "拍板", "rows": [{"message": "找不到此操作。"}]}
    assert i18n.localize_payload(payload, "zh-Hant-TW") == payload
    english = i18n.localize_payload(payload, "en")
    assert english["message"] == "Page not found."
    assert english["rows"][0]["message"] == "Operation not found."
    assert english["title"] == "拍板"
    assert i18n.localize_payload({"message": "unknown"}, "en") == {"message": "unknown"}


def test_t_uses_fallback_and_warns_once(monkeypatch, tmp_path) -> None:
    assert i18n.catalog().t("ui.language", "en") == "Interface language"
    assert i18n.catalog().t("ui.language", "zh-Hant-TW") == "介面語言"
    assert i18n.catalog().t("ui.language", "de") == "Oberflächensprache"  # batch B translated de
    assert i18n.catalog().t("ui.language", "ja") != "Interface language"  # ja is translated
    assert i18n.catalog().t("no.such.key", "en") == "no.such.key"
    # Key-level fallback to the source locale stays covered even though no
    # skeleton locale is left after batch B: a locale file missing a key
    # yields the zh-Hant-TW value.
    (tmp_path / "zh-Hant-TW.json").write_text(
        json.dumps({"entries": {"ui.language": "介面語言"}}), encoding="utf-8")
    (tmp_path / "en.json").write_text(json.dumps({"entries": {}}), encoding="utf-8")
    partial = i18n.Catalog(tmp_path)
    assert partial.t("ui.language", "en") == "介面語言"


@pytest.fixture()
def studio(tmp_path: Path):
    servers = []

    def start() -> StudioServer:
        server = StudioServer(0, Receipts.open(tmp_path))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_served_page_follows_accept_language(studio) -> None:
    server = studio()
    status, headers, body = http(server.origin, "/", accept_language="en-US,en;q=0.9")
    assert status == 200
    text = body.decode("utf-8")
    assert headers["Content-Type"].startswith("text/html")
    assert '<html lang="en"' in text
    assert json.loads(BOOTSTRAP.search(text).group(1))["locale"] == "en"
    # zh-Hant-TW (no header) keeps the original page.
    status, _, body = http(server.origin, "/")
    assert b"<title>" in body and "拍板".encode("utf-8") in body
    # Unsupported language falls back to the source locale.
    status, _, body = http(server.origin, "/", accept_language="th-TH")
    assert status == 200 and "拍板".encode("utf-8") in body


def test_locale_assets_are_served(studio) -> None:
    server = studio()
    for asset, mime in [("/locales/index.js", "text/javascript"),
                        ("/locales/dom.js", "text/javascript"),
                        ("/locales/ui.js", "text/javascript"),
                        ("/locales/en.json", "application/json")]:
        status, headers, body = http(server.origin, asset)
        assert status == 200, asset
        assert headers["Content-Type"].startswith(mime)
        assert body
    status, _, body = http(server.origin, "/locales/en.json")
    assert len(json.loads(body)["entries"]) > 1200


def test_language_setting_persists_and_renders(studio) -> None:
    server = studio()
    status, _, body = http(server.origin, "/api/ui-settings", accept_language="de-DE")
    assert status == 200
    state = json.loads(body)
    assert state["language"] == "de" and state["setting"] is None
    assert state["source"] == "accept-language"
    assert state["supported"] == list(LOCALES)

    status, _, body = http(server.origin, "/api/ui-settings", method="PUT", payload={"language": "ja"})
    assert status == 200
    assert json.loads(body)["setting"] == "ja"
    status, _, body = http(server.origin, "/")
    assert '<html lang="ja"' in body.decode("utf-8")

    # Persisted across a restart, without any Accept-Language header.
    second = studio()
    status, _, body = http(second.origin, "/api/ui-settings")
    assert json.loads(body)["setting"] == "ja"
    status, _, body = http(second.origin, "/")
    assert '<html lang="ja"' in body.decode("utf-8")

    # Clearing the setting falls back to Accept-Language again.
    status, _, body = http(second.origin, "/api/ui-settings", method="PUT",
                           payload={"language": None})
    assert status == 200 and json.loads(body)["setting"] is None
    status, _, body = http(second.origin, "/", accept_language="ko-KR")
    assert '<html lang="ko"' in body.decode("utf-8")


@pytest.mark.parametrize("payload", [{"language": "th"}, {"lang": "en"}, {}, {"language": 3}])
def test_language_setting_rejects_bad_payloads(studio, payload) -> None:
    server = studio()
    status, _, body = http(server.origin, "/api/ui-settings", method="PUT", payload=payload,
                           accept_language="en-US")
    assert status == 422
    assert json.loads(body)["message"] == "Verify the language setting."


def test_api_messages_are_localized(studio) -> None:
    server = studio()
    status, _, body = http(server.origin, "/api/no-such-endpoint", accept_language="en-US")
    assert status == 404
    message = json.loads(body)["message"]
    assert message == "Page not found."
    status, _, body = http(server.origin, "/api/no-such-endpoint")
    assert status == 404 and CJK.search(json.loads(body)["message"])
