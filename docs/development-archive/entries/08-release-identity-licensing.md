# 發行身分、授權與公開表面

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository：GPL-3.0-only，Copyright © 2026 林宏達。第三方元件依下列各自授權；本條目只記錄授權與來源，不重製第三方素材。 |

## 問題

應用程式的名稱、版本、作者與授權若散落在程式與文件各處，公開表面就會不一致，也容易在發行時漏掉第三方告知。歷史授權與實際散布範圍更需要明確區分，否則會把未散布的元件誤列為已散布。

## 原則

發行身分只有一個權威來源，讀取時驗證授權與作者；公開網址在正式發行設定提供前保持未設定。第三方清單分別記錄已散布的改作來源、未散布的上游，以及由使用者自行安裝的相依與執行環境。公開表面以測試固定，並掃描私有品牌字樣。

## 試過與失敗

先前版本把產品名稱與版本散在程式與文件中，也沒有可查詢的發行身分。`a24ab40` 收斂為 `production/release.json`、`production/release_info.py` 與公開表面守門測試；歷史上的 MIT 授權與 `comfyui-auto-drama` 的 MIT 改作告知都保留，不因後來的 GPL-3.0-only 而撤回。

## 決策

- `production/release.json` 是名稱、版本、作者、授權與公開網址的唯一來源；`release_info.py` 要求 GPL-3.0 與非空作者。
- `LICENSE` 為 GPL-3.0 全文，測試以 SHA-256 鎖定；`COPYRIGHT`、`NOTICE`、`THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_LICENSES.json` 與 `LICENSES/` 一併保留。
- 第三方清單區分 `distributed_adapted_source` 與 `not_distributed_third_party_source`；`used_in` 必須是實際含授權素材的出貨檔。
- 公開表面清單以測試固定，並檢查私有品牌字樣與授權／作者字串。

## 目前狀態

現役。`/api/about` 由 `about_payload()` 提供 JSON；`tests/test_public_surfaces.py` 與 `tests/test_release_info.py` 驗證授權全文、第三方清單、README 連結與公開網址契約。

## 授權與來源

- 本專案原始碼：GPL-3.0-only，Copyright © 2026 林宏達；全文見 `LICENSE`。
- comfyui-auto-drama：MIT，Copyright (c) 2026 comfyui-project contributors，[comfyui-auto-drama](https://github.com/qiukaihui/comfyui-auto-drama)；改作於 `production/failure_codes.py` 與 `production/assemble_comfy.py`，告知全文見 `LICENSES/comfyui-auto-drama-MIT.txt`。
- Clapperboard／LS5 through v2.0.2：MIT，權利人 ntsun；歷史授權原文保留於 `LICENSES/LS5-through-v2.0.2-MIT.txt`。
- 未散布的外部執行環境：ComfyUI（GPL-3.0-or-later，[官方 repository](https://github.com/Comfy-Org/ComfyUI)）、FFmpeg（[授權說明](https://ffmpeg.org/legal.html)）、CPython（[授權](https://docs.python.org/3.14/license.html)）、SQLite（[版權](https://www.sqlite.org/copyright.html)）；條款與散布狀態見 `THIRD_PARTY_NOTICES.md`。

## 證據

- `production/release.json` 是目前發行身分。
- `production/release_info.py:21` 指向發行檔，`production/release_info.py:22` 固定授權 id，`production/release_info.py:75` 是讀取入口，`production/release_info.py:102` 是 About payload。
- `THIRD_PARTY_NOTICES.md:1` 起是第三方告知與散布邊界。
- `tests/test_public_surfaces.py:62` 鎖定 GPL 全文，`tests/test_public_surfaces.py:72` 驗證公開表面，`tests/test_public_surfaces.py:95` 驗證授權檔，`tests/test_public_surfaces.py:111` 驗證第三方清單與發行版本一致。
- `tests/test_release_info.py:43` 驗證發行契約，`tests/test_release_info.py:52` 驗證版本控管且無虛構網址，`tests/test_release_info.py:87` 驗證必須為 GPL-3.0。
- commit `a24ab40`（2026-11-29）。

## 相關

- [十語系目錄管線](07-i18n-pipeline.md)
- [舊引擎與能力的退役收斂](11-retired-engine-capabilities.md)
- [第三方告知](../../../THIRD_PARTY_NOTICES.md)
- [開發紀錄索引](../README.md)

## English summary

Release identity lives in one manifest and is validated when read: the license must be GPL-3.0 and the author must be present, while public URLs stay unset until a formal release defines them. Third-party notices separate adapted source that is actually distributed from external runtimes and dependencies the user installs. Public-surface tests pin the GPL text, the licence files and the absence of private branding tokens.

