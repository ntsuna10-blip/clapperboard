# 十語系目錄管線

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

十個語系的介面字串若逐處手改，目錄很快就與程式碼漂移；來源字串與翻譯的插值位置不一致時，畫面會顯示壞掉的句子。API 回傳的訊息也必須翻譯，不能只處理 DOM。

## 原則

`zh-Hant-TW` 是來源語，目錄由程式碼中的可見字串抽取產生，`--check` 模式比對提交檔是否漂移。每個語系與來源同鍵序、同插值位置；再用腳本感知規則擋掉語言洩漏。缺鍵時回退來源語並只警告一次，不讓頁面壞掉。

## 試過與失敗

曾在主機政策變更後出現目錄落後，`27f3e56` 重新同步十個語系目錄。只做 DOM 層替換也不夠：API 的 `message`／`detail` 不在 DOM 內，因此伺服器端另做一層只處理這兩個鍵的 payload 本地化。

## 決策

- 十個固定語系：zh-Hant-TW、en、zh-Hans、pt-BR、ja、id、de、ru、fr、ko；不由程式任意新增。
- `tools/i18n/extract.py` 抽取 `web/index.html`、`web/*.js` 與 `studio.py` 的可見字串，註解、log、識別字與 CSS 選擇器不進入目錄。
- 模板字面值的插值保留為 `{v1}`、`{v2}` 佔位符，翻譯可重組語序。
- `tools/i18n/check.py` 檢查鍵集合、佔位符、腳本洩漏與目錄 metadata；en 等拉丁語系不得殘留 CJK。
- 瀏覽器端 `t()` 缺鍵時回退 zh-Hant-TW 並只記錄一次；伺服器端缺鍵同樣回退來源文字。
- DOM 橋接只套用在非來源語系，來源語系畫面保持原樣。

## 目前狀態

現役。伺服器輸出、瀏覽器 `t()` 與舊畫面 DOM 橋接共用同一批目錄；`extract.py --check`、`check.py` 與 Node 端載入器測試都在測試套件中執行。

## 授權與來源

本 repository 原創程式碼與目錄，GPL-3.0-only。本條目未使用第三方程式碼或文件文字。

## 證據

- `i18n.py:26` 是目錄路徑，`i18n.py:27` 與 `i18n.py:28` 固定來源語與支援語系，`i18n.py:29` 限定只本地化訊息鍵。
- `i18n.py:225` 是 payload 本地化入口。
- `web/locales/index.js:120` 是瀏覽器 `t()`，`web/locales/index.js:124` 是缺鍵回退。
- `tools/i18n/extract.py:38` 是來源語，`tools/i18n/extract.py:45` 是可見字元判定，`tools/i18n/extract.py:407` 是 CLI 入口（`tools/i18n/extract.py:409` 為 `--check`）。
- `tools/i18n/check.py:80` 是腳本洩漏判定，`tools/i18n/check.py:105` 是完整檢查。
- `tests/test_i18n.py:58` 驗證目錄對等與洩漏，`tests/test_i18n.py:81` 驗證抽取不漂移，`tests/test_i18n.py:135` 驗證英文畫面，`tests/test_i18n.py:161` 驗證缺鍵只警告一次。
- commits `0d5989c`、`27f3e56`、`d311b3b`（皆 2026-11-29）。

## 相關

- [發行身分、授權與公開表面](08-release-identity-licensing.md)
- [語言詞彙表](../../../docs/UI-LOCALES.md)
- [開發紀錄索引](../README.md)

## English summary

The zh-Hant-TW source catalog is extracted from visible strings in the HTML, browser modules and server messages, then checked for key parity, placeholder equality and language-specific character leaks. Ten fixed locales consume the same catalog from the browser loader and the server renderer, with a single-warning fallback to the source language. Template values survive as placeholders so translations can reorder a sentence without breaking it.

