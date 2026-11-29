# 插件安裝交易、跨程序鎖與相容性解析

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

安裝或更新插件時直接寫入版本目錄，程序一旦被中止或驗證失敗，就留下半套版本。並行安裝共用同一個 staging 目錄時會互相刪除。不相容的 manifest 若拖到執行期才發現，使用者已經付出安裝成本。

## 原則

先驗證再寫入，一次交易只使用一個專屬 staging 目錄，state 的讀取與寫回由同一把跨程序鎖保護。manifest 宣告的 core 範圍、契約、平台與衝突在部署前解析成一份具體的拒絕理由清單；依賴則以離線、純函式方式先排出順序與雜湊，才開始寫入。

## 試過與失敗

早期版本直接複製到目標目錄，失敗後再清理，殘留與並行競態都由測試抓出（`e3ef4d7`）。改成 `staged_install` 與 `.install.lock` 之後（`329d6d5`），並行安裝與失敗回滾才穩定；ZIP 解壓的容量、數量、符號連結與重複成員上限則是後續補上（`bb9fa06`）。

## 決策

- 鎖檔位於插件資料目錄的 `.install.lock`，以 O_CREAT|O_EXCL 建立，記錄 owner PID 與時間；有界等待，只有能證明 owner 已死或已過期才回收。
- 每筆交易使用 `.stage-<uuid>` 目錄，驗證、複製、解壓完成後才以一次 rename 換上版本目錄。
- 失敗時保留舊版可執行，不留下半套版本目錄；更新先把新版本 stage 好，再替換。
- `check_compatibility` 以固定順序檢查 core 範圍、契約、平台、衝突與依賴版本，回傳全部理由而不是只回第一個錯誤。
- 依賴規劃（`production/plugin_deps.py`）不連網、不隨機，遠端項目必須帶固定 sha256 才能進入計畫。

## 目前狀態

現役。插件中心的一般安裝、ZIP 上傳、索引安裝、更新、停用與移除都走同一把鎖與同一套交易；相容性解析同時供部署、更新與索引安裝使用。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。本條目未使用第三方程式碼或文件文字；ZIP 處理使用 Python 標準庫。

## 證據

- `production/plugin_registry.py:13` 說明安裝交易、鎖與 staging 規則。
- `production/plugin_registry.py:141` 定義鎖檔名稱；`production/plugin_registry.py:232` 取得鎖；`production/plugin_registry.py:330` 以鎖包住一次 state 讀寫。
- `production/plugin_registry.py:592` 是相容性解析；`production/plugin_registry.py:881` 是分階段安裝；`production/plugin_registry.py:1566` 是部署；`production/plugin_registry.py:1944` 是更新。
- `production/plugin_deps.py:21` 定義相依計畫 schema；`production/plugin_deps.py:169` 產生計畫；`production/plugin_deps.py:222` 驗證計畫。
- `tests/test_plugin_install_tx.py:61` 驗證並行交易不共用 staging，`tests/test_plugin_install_tx.py:100` 驗證死鎖回收，`tests/test_plugin_install_tx.py:142` 驗證失敗保留舊版，`tests/test_plugin_install_tx.py:254` 驗證高壓縮比封裝被拒。
- `tests/test_plugin_compat.py:86` 驗證 core 範圍，`tests/test_plugin_compat.py:199` 驗證完整宣告的插件可部署。
- `tests/test_plugin_deps.py:112` 驗證遠端項目必須固定 sha256，`tests/test_plugin_deps.py:237` 驗證計畫可重現且不改輸入。
- commits `329d6d5`、`64fea12`、`e3ef4d7`、`bb9fa06`（皆 2026-11-29）。

## 相關

- [插件宿主隔離與失敗分類](01-plugin-host-isolation.md)
- [能力派送：插件優先與有界核心回退](03-plugin-dispatch-fallback.md)
- [插件 SDK 契約](../../../development/PLUGIN_SDK.md)
- [開發紀錄索引](../README.md)

## English summary

Plugin installs and updates are staged in a private transaction directory and only become visible after validation succeeds. A cross-process lock serialises state changes, reclaims only provably stale owners, and keeps the previous version runnable on failure. Manifest compatibility and dependency ordering are resolved offline into a concrete reason list before anything is written.

