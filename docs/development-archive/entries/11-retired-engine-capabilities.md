# 舊引擎與能力的退役收斂

| 項目 | 內容 |
| --- | --- |
| 分類 | 已退役（retired） |
| 狀態 | 已退役；只保留讀取舊收據，不得重開或作為新流程入口 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼與清冊，GPL-3.0-only；相關外部執行環境依其自身授權，未散布於 repository。 |

## 問題

ComfyUI 本機工作流、llama.cpp 本機語言模型、VOAI 雲端配音與 Comfy Cloud 曾是並存的能力。把它們留在正式清單不只增加維護面，也會讓新流程誤用已停止維護或失去授權的路徑；直接刪除又會讓舊收據失去對照。

## 原則

退役是一種資料狀態，不是刪除檔案。退役條目保留原用途、限制與來源，只允許讀取歷史收據，不得重開或成為新流程入口。共用能力清冊固定六種狀態，研究與候選能力不得標為正式。

## 試過與失敗

第一階段先把它們保留為 fallback，形成新舊雙軌；`901c2a3` 在共用清冊退役六項舊引擎能力，`01c5131` 進一步退役本機 Qwen 語言模型、VOAI 配音與 Comfy Cloud 工作流，並移除核心對應的直接依賴。雙軌清除後，新流程改由插件或既有本機路徑提供。

## 決策

- 退役能力在清冊中標為 `retired`，並在限制欄寫明只供歷史收據對照。
- 舊收據與舊出口保留可讀，不因退役而刪除。
- 新流程不得呼叫退役能力，也不得把退役能力重新包裝成插件回歸。
- 能力狀態語彙固定：formal、optional、experimental、not_integrated、retired、incompatible。
- 清冊由程式產生 `web/capabilities.json`，供部署推薦與可搜尋介面共用。

## 目前狀態

已退役。目前的自動產線與排程鏈只使用現役本機模組與已安裝插件；退役條目可在共用清冊與 `web/capabilities.json` 查到。

## 授權與來源

本 repository 的清冊與程式碼為 GPL-3.0-only。被退役的外部執行環境（例如 ComfyUI）由使用者另行安裝，條款與散布狀態見 `THIRD_PARTY_NOTICES.md` 第 4 節；本條目不重製其程式碼或素材。

## 證據

- `production/capability_catalog.py:8` 說明狀態語彙邊界，`production/capability_catalog.py:26` 定義六種狀態。
- `production/capability_catalog.py:160`、`production/capability_catalog.py:184`、`production/capability_catalog.py:223`、`production/capability_catalog.py:238`、`production/capability_catalog.py:353`、`production/capability_catalog.py:364` 分別是已退役的生圖、生影、文字模型、視覺審查、VOAI 配音與 Comfy Cloud 條目。
- `web/capabilities.json:108` 與 `web/capabilities.json:149` 是清冊輸出的退役條目位置。
- `tests/test_adaptive_deploy.py:15` 驗證清冊 schema 與正式邊界，`tests/test_adaptive_deploy.py:312` 驗證 3D 候選不自動下載，`tests/test_adaptive_deploy.py:345` 驗證雲端能力不被回報為本機已安裝。
- commits `901c2a3`、`01c5131`（皆 2026-11-29）。

## 相關

- [研究與候選能力的隔離](12-research-isolation.md)
- [發行身分、授權與公開表面](08-release-identity-licensing.md)
- [第三方告知](../../../THIRD_PARTY_NOTICES.md)
- [開發紀錄索引](../README.md)

## English summary

Retirement is a catalog status, not a file deletion: retired capabilities keep their purpose, limits and source so old receipts remain readable, but they cannot be reopened or used as a new entry point. The shared catalog uses a fixed status vocabulary, and the legacy ComfyUI, local LLM, VOAI and Comfy Cloud capabilities were retired together with their direct core dependencies.

