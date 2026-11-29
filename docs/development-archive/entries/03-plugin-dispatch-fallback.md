# 能力派送：插件優先與有界核心回退

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

同一個產線能力可能由插件或核心提供。失敗後一律重試，會重複付費或重複生成；完全不做回退，又會讓單一插件故障中斷整條產線。兩者都會讓正式收據對不上實際副作用。

## 原則

插件優先、核心有界回退。只有能證明請求從未送達的失敗才自動重試；可能已產生副作用的失敗直接回退，並把原因寫進插件狀態。正式結果仍由核心提交，插件只回傳資料與檔案。

## 試過與失敗

重試策略原先沒有區分失敗類型，逾時與非零退出都可能被再送一次。`bb9fa06` 收斂成只對 `spawn_error` 重試、`timeout` 僅在 manifest 宣告 `idempotent` 時重試一次；其餘錯誤不再重送。把核心回退另寫成第二條管線的方向也被否決，現有 stage 函式已可直接作為 fallback。

## 決策

- 派送順序：探測能力 → 選擇插件 → 隔離宿主呼叫 → 失敗分類 → 核心回退。
- 重試上限 2 次；只有 `spawn_error` 保證請求未送達，`timeout` 需 manifest 明確宣告 `idempotent`。
- 非零退出、協定錯誤、超量回應與插件自報錯誤都不重試，直接回退。
- 回退結果與原因記錄在插件狀態，正式收據由核心寫入。
- 插件模式（auto／hybrid／manual）由 registry 的單一選路 helper 決定，不在派送層重複實作。

## 目前狀態

現役。自動產線的 KEYFRAMES 與 CLIPS 階段先走插件派送，沒有可用插件或插件失敗時回退到核心實作；排程 runner 的 ANIMATION 階段刻意沒有核心回退，缺少插件時直接失敗。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。本條目未使用第三方程式碼或文件文字。

## 證據

- `production/plugin_dispatch.py:1` 說明插件優先與核心回退契約。
- `production/plugin_dispatch.py:24` 設定重試上限；`production/plugin_dispatch.py:31` 是可否重試的判定；`production/plugin_dispatch.py:54` 是派送入口。
- `production/auto_producer.py:82` 定義可插件化的階段能力；`production/auto_producer.py:1698` 與 `production/auto_producer.py:1721` 接上派送與回退記錄。
- `tests/test_plugin_dispatch.py:56` 驗證無插件時走核心，`tests/test_plugin_dispatch.py:69` 驗證插件失敗回退，`tests/test_plugin_dispatch.py:134` 驗證非冪等逾時不重試，`tests/test_plugin_dispatch.py:145` 驗證冪等逾時只重試一次，`tests/test_plugin_dispatch.py:158` 驗證有副作用的失敗從不重試。
- commits `12cb8b8`、`dc10256`、`bb9fa06`（皆 2026-11-29）。

## 相關

- [插件宿主隔離與失敗分類](01-plugin-host-isolation.md)
- [插件安裝交易、跨程序鎖與相容性解析](02-plugin-install-pipeline.md)
- [無 Studio 的排程製片鏈](06-scheduled-production.md)
- [開發紀錄索引](../README.md)

## English summary

Dispatch prefers an installed plugin and falls back to the core implementation when no usable plugin exists or the plugin fails. Only a spawn error is retried automatically; a timeout gets one retry only when the manifest declares the adapter idempotent, and every other failure goes straight to the fallback because the side effect may already have happened. The core remains the only writer of formal outcomes.

