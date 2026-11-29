# 插件宿主隔離與失敗分類

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

生成插件若在核心行程內執行，任何插件錯誤都可能拖垮工作室，核心也會被迫匯入插件程式碼。插件 stdout 沒有上限時，一個失控的適配器足以耗盡核心記憶體；子行程樹也不保證隨父行程結束。

## 原則

核心與插件之間只隔著行程邊界與一份 JSON。宿主啟動獨立行程，用 stdin 送一次請求、從 stdout 讀一次回應；失敗先分類，再決定重試或回退。正式結果一律由核心提交，插件只回傳資料與檔案。

## 試過與失敗

可執行的第一版已把插件移出核心行程，但輸出上限與環境隔離是後來補上的。在此之前，超過 1 MB 的回應與大量 stderr 會整段讀進核心記憶體。補強後改為讀取時即計數，並把 stderr 串流到有上限的暫存檔，超量或逾時都終止子行程樹（`2b49c29`）。

## 決策

- 協定固定為 `stdin-json/1`：一個請求、一個回應。
- 失敗分類為 `timeout`、`nonzero_exit`、`protocol_error`、`oversized_response`、`spawn_error`。
- 回應上限 1,000,000 bytes；stdout 邊讀邊計數，超過上限即拒絕並終止行程。
- 子行程只取得允許清單內的環境變數（PATH、SYSTEMROOT、TEMP、TMP、PYTHONIOENCODING、PYTHONUTF8），不繼承憑證或資料庫控制代碼。
- 呼叫端只處理宿主回報的分類，不依賴插件自己的例外型別。

## 目前狀態

現役。自動產線的 KEYFRAMES／CLIPS 插件階段與無 Studio 排程 runner 的 ANIMATION 階段都經此宿主執行。測試涵蓋逾時、非零退出、壞 JSON、超量輸出、環境限制與執行緒清理。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。本條目未使用第三方程式碼或文件文字。

## 證據

- `production/plugin_host.py:28` 定義 `stdin-json/1` 協定。
- `production/plugin_host.py:30` 設定回應上限；`production/plugin_host.py:89` 在讀取時檢查是否超量。
- `production/plugin_host.py:35` 列出五種失敗分類。
- `production/plugin_host.py:51` 只從環境變數允許清單組出子行程環境。
- `production/plugin_host.py:205` 是主要呼叫入口；`production/plugin_host.py:284` 是健康檢查。
- `tests/test_plugin_host.py:80`、`tests/test_plugin_host.py:103`、`tests/test_plugin_host.py:110` 分別驗證逾時、超量回應與環境限制。
- `tests/test_plugin_host_caps.py:118` 驗證 stdout 洪水，`tests/test_plugin_host_caps.py:178` 驗證暫存檔與執行緒清理。
- commit `458451f`（2026-11-29）新增宿主；commit `2b49c29`（2026-11-29）補上輸出上限。

## 相關

- [插件安裝交易、跨程序鎖與相容性解析](02-plugin-install-pipeline.md)
- [能力派送：插件優先與有界核心回退](03-plugin-dispatch-fallback.md)
- [插件 SDK 契約](../../../development/PLUGIN_SDK.md)
- [開發紀錄索引](../README.md)

## English summary

The plugin host runs every external adapter in a separate process that exchanges one JSON request and one response over stdin and stdout. Timeouts, non-zero exits, malformed output, oversized output and spawn failures are classified before the core decides to retry or fall back. A restricted environment and hard output caps keep a faulty adapter from taking down the studio or reaching credentials.

