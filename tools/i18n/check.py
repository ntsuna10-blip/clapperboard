"""Locale catalog validation for the ten fixed languages of 拍板.

Checks, for every file under ``web/locales/``:

1. key sets are identical to the zh-Hant-TW source catalog;
2. ``{vN}`` placeholders match the source entry;
3. no source-language or wrong-script text leaks into a translated locale;
4. metadata is consistent (source locale flag, complete/skeleton status).

Leak rules are script-aware, because a blanket "no CJK" rule cannot describe
Japanese, Korean or Chinese:

* ``en``, ``pt-BR``, ``de``, ``ru``, ``fr``: no CJK at all.
* ``ja``: kana and Japanese kanji are expected.  A value leaks when it carries
  Chinese-only simplified glyphs or Chinese-only punctuation (``，`` ``；``).
* ``ko``: Hangul is expected; no Han, kana, CJK punctuation or fullwidth forms.
* ``id``: Latin only.
* ``zh-Hans``: Chinese is expected; a value leaks when it carries a
  Traditional-only glyph (the 繁/简 counterpart differs).

The unified product name ``拍板`` is the only CJK token allowed in a translated
value; everything else must follow the per-locale script rules above.

Usage:
    python tools/i18n/check.py
    python tools/i18n/check.py --report ../../evidence/i18n_check.json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOCALES = ROOT / "web" / "locales"
SUPPORTED = ("zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
SOURCE_LOCALE = "zh-Hant-TW"
PRODUCT_NAME = "拍板"
NON_CHINESE = ("en", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")

# Any CJK block (Han, kana, CJK punctuation, fullwidth forms).
CJK = re.compile(r"[\u2e80-\u2fff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
CJK_PUNCT = re.compile(r"[\u2e80-\u2fff\u3000-\u303f\uff00-\uffef]")

# Glyphs that are standard in PRC Simplified Chinese but not in Japanese
# (Japanese uses a different shinjitai or a different word).  Shared glyphs
# such as 数, 点, 制, 准, 需, 必, 已, 向, 与, 記, 定 are deliberately absent.
CN_SIMPLIFIED_ONLY = set(
    "设说让见这们个时单开关网页检视频导费额档录节错误响应载连线权据处种样级为发"
    "现实际间题过进运转换选择确认执结续复归场头专业务员团队层显图资讯软电隐码验"
    "证询详细则规谈论议计划记忆谁请谢对该变删库构环广无长门问决办边买卖价两车话"
    "语读听觉给带较够输项补绪标签览浏萤备类华脑络统帐户帮东终况岁龄儿吗吧呢么"
    "们经还从对给储什很您咱啥嘛哦呀啦"
)
# Traditional-only glyphs: a PRC-simplified value must never contain these.
TRADITIONAL_ONLY = set(
    "們這個時開關說讓內麼網頁檢視頻導備費額檔錄畫節點數錯誤響應載連線權製據處種"
    "樣級與為來會後發現實際間題過進運轉換選擇確認執結續斷復歸屬場頭專業務員團隊"
    "層顯圖資訊軟電隱碼驗證詢詳細則規談論議計劃記憶誰請謝對該變刪庫構環廣無長門"
    "問決辦邊買賣價兩車話語讀聽覺給帶較夠輸項補緒標簽覽瀏螢週帳戶臺灣龍藝術攝機"
    "燈鏡準僅並於幾髮鬥麗風雲飛馬鳥魚麥黃黨齊裡係範彙佔戲劇觀賞傳統幣溫佈終東幫"
    "訊錯誤與內設稱樂戰華國將隨鍵盤儲組織訓適腦體"
)


def load(locale: str) -> dict:
    return json.loads((LOCALES / f"{locale}.json").read_text(encoding="utf-8"))


def placeholders(text: str) -> list[str]:
    return sorted(PLACEHOLDER.findall(text))


def leak_violations(locale: str, value: str) -> list[str]:
    """Return the script-leak reasons for one translated value (empty = clean)."""
    # The product name is written 拍板 in every language; strip that one token
    # before the script rules so any other CJK text still leaks.
    value = value.replace(PRODUCT_NAME, "")
    found: list[str] = []
    if locale in {"en", "pt-BR", "de", "ru", "fr"}:
        found.extend(match.group(0) for match in CJK.finditer(value))
    elif locale == "ja":
        for char in value:
            if char in CN_SIMPLIFIED_ONLY:
                found.append(char)
            elif char in {"，", "；"}:
                found.append(char)
    elif locale == "ko":
        found.extend(match.group(0) for match in HAN.finditer(value))
        found.extend(match.group(0) for match in KANA.finditer(value))
        found.extend(match.group(0) for match in CJK_PUNCT.finditer(value))
    elif locale == "id":
        found.extend(match.group(0) for match in CJK.finditer(value))
    elif locale == "zh-Hans":
        found.extend(char for char in value if char in TRADITIONAL_ONLY)
    return found


def check() -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    stats: dict[str, dict] = {}
    source = load(SOURCE_LOCALE)
    source_entries = source["entries"]
    if not source.get("source_locale"):
        errors.append(f"{SOURCE_LOCALE}: missing source_locale flag")
    for locale in SUPPORTED:
        if locale != SOURCE_LOCALE and not (LOCALES / f"{locale}.json").exists():
            errors.append(f"{locale}: catalog file missing")
    for locale in SUPPORTED:
        payload = load(locale)
        entries = payload.get("entries", {})
        stats[locale] = {
            "keys": len(entries),
            "status": payload.get("status"),
            "cjk_values": sum(1 for value in entries.values() if CJK.search(value)),
            "leak_values": sum(1 for value in entries.values() if leak_violations(locale, value)),
        }
        if payload.get("locale") != locale:
            errors.append(f"{locale}: locale field is {payload.get('locale')!r}")
        if payload.get("keys") != len(entries):
            errors.append(f"{locale}: keys field {payload.get('keys')} != {len(entries)} entries")
        missing = sorted(set(source_entries) - set(entries))
        extra = sorted(set(entries) - set(source_entries))
        if missing:
            errors.append(f"{locale}: {len(missing)} missing keys (first: {missing[:5]})")
        if extra:
            errors.append(f"{locale}: {len(extra)} unknown keys (first: {extra[:5]})")
        if list(entries) != list(source_entries):
            warnings.append(f"{locale}: key order differs from {SOURCE_LOCALE}")
        for key in source_entries:
            if key not in entries:
                continue
            if placeholders(source_entries[key]) != placeholders(entries[key]):
                errors.append(f"{locale}: placeholder mismatch for {key}")
        if locale != SOURCE_LOCALE:
            leaked = [key for key, value in entries.items()
                      if value and leak_violations(locale, value)]
            if leaked:
                errors.append(f"{locale}: {len(leaked)} script-leak values (first: {leaked[:5]})")
        if locale == SOURCE_LOCALE:
            cjk_free = [key for key, value in entries.items() if not CJK.search(value)]
            if cjk_free:
                warnings.append(f"{SOURCE_LOCALE}: {len(cjk_free)} entries without CJK text")
        if locale != SOURCE_LOCALE and payload.get("status") not in {"complete", "skeleton"}:
            errors.append(f"{locale}: unexpected status {payload.get('status')!r}")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "source_keys": len(source_entries), "locales": stats}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate 拍板 locale catalogs.")
    parser.add_argument("--report", type=pathlib.Path, help="write the JSON result here")
    args = parser.parse_args(argv)
    result = check()
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n",
                               encoding="utf-8", newline="\n")
    print(f"source keys: {result['source_keys']}")
    for locale, row in result["locales"].items():
        print(f"  {locale:12s} keys={row['keys']:5d} status={row['status']:9s} "
              f"cjk-values={row['cjk_values']:5d} leak-values={row['leak_values']:3d}")
    for message in result["warnings"]:
        print(f"warning: {message}")
    if result["ok"]:
        print("OK: parity and leak checks passed")
        return 0
    for message in result["errors"]:
        print(f"error: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
