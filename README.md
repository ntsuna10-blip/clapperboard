# 拍板 Clapperboard

拍板是 Windows 影片製作工作室，包含作品規劃、分鏡與素材管理、插件執行、聲畫組裝、審片及交付。核心保存作業與成果版本；模型、外部引擎與雲端服務依使用者選擇和實際部署條件提供能力。

## 下載與版本

目前公開發行為 [v2.4.4](https://github.com/ntsuna10-blip/clapperboard/releases/tag/v2.4.4)。請依該 Release 的檔案與安裝說明使用，不把 GitHub 原始碼下載當成完整安裝。

| 身分 | 本次核對結果 |
| --- | --- |
| GitHub Release／核心包 manifest | 2.4.4 |
| 核心包 | `clapperboard-core-2.4.4-20261201.zip` |
| 來源基準 | `8ebd732b128f07b3b804e2ef8eb66c73199ebc8d` |
| 該基準 `production/release.json` | 2.4.3；與核心包版本不同，尚未在本次文件整理中修改 |
| 本次驗證 | 下載檔摘要、內容清單及腳本閱讀；未執行 Windows 安裝或製片 |

完整摘要與限制見 [發行證據](RELEASE-EVIDENCE.md)。安裝後仍應以該安裝的 manifest、版本回報及執行證據判斷狀態。

## 安裝核心包

v2.4.4 是精簡核心包，**不內附 Python runtime、第三方引擎或模型權重**。它與舊版內附 runtime 的可攜包不同。

1. 從上述 Release 下載核心 ZIP，核對摘要後解壓縮。
2. 閱讀包內 `CORE-INSTALL.ps1` 的選項，執行安裝；`CORE-START.cmd` 在缺少安裝紀錄時也會呼叫安裝器。
3. 安裝器需要可用的 Python 3.10 以上版本。找不到時會詢問是否下載官方 Python；一般相依套件安裝使用 `requirements-lock.txt`，未備妥快取時需要網路。
4. 完成後使用 `CORE-START.cmd` 開啟 Studio，再依作品需求準備外部引擎、模型與授權服務。

安裝器預設會在找到 Node 時執行包內代理整合腳本，也會嘗試插件部署。若不需要代理整合，可在安裝時使用 `-SkipAgents`。`-SkipDependencies` 只適用於已備妥並可通過檢查的相依套件；它不讓缺少套件的環境變得可用。現有腳本沒有宣告可用的 `-SkipPlugins` 參數，不能把它當作選項。這些行為來自本次腳本閱讀，尚未完成乾淨 Windows 安裝驗收。

核心包提供基礎程式與插件來源，不保證任何指定模型可在目前硬體直接執行。ComfyUI、Blender、本機推論與雲端供應商由使用者選配；模型、聲線、素材及服務依各自授權與費用規則使用。

## 功能與實際可用性

| 領域 | 公開程式提供的基礎 | 使用前仍需確認 |
| --- | --- | --- |
| 作品與導演 | 結構化企劃、逐鏡要求、素材與版本控制 | 入口是否完整傳遞要求、成果是否經採納 |
| 製作執行 | 持久化作業、階段、停止與局部修復機制 | 授權政策、正式路由、外部工作及環境可用性 |
| 插件 | 登錄、安裝、相容性、資源與派送契約 | 模型／引擎、依賴、資源及本次輸出種類 |
| 聲畫與交付 | 對白窗口、混音、組裝與技術檢查 | 必要內容、聲線／表演、藝術品質與交付版本 |
| 代理與 MCP | 原生工具與既有橋接入口 | 每個入口支援的作業領域與實際執行證據 |

程式碼存在不等於本機已安裝；任務完成不等於作品符合導演要求。無法確認時保留原因與未知狀態，不能用舊版測試總數或介面顯示取代真實成果。正式製作與發布受 [執行政策](docs/EXECUTION-POLICY.md) 控制；安裝不會自動取得製片或發布授權。

## 文件

- [使用、開發與契約文件總覽](docs/README.md)
- [研究與工程決策](docs/development-archive/README.md)
- [插件作者指南](development/PLUGIN_SDK.md)
- [Studio 前後端契約](docs/FRONTEND-API-CONTRACT.md)
- [測試範圍與執行方式](tests/README.md)
- [變更紀錄](CHANGELOG.md)與[發行說明](release-notes.md)
- [貢獻指南](CONTRIBUTING.md)與[安全回報](SECURITY.md)

介面保留十語政策，以繁體中文 `zh-Hant-TW` 為來源及回退語言；其他語系包含 en、zh-Hans、ja、ko、id、pt-BR、de、ru、fr。目錄檢查與翻譯品質的範圍見 [UI 語系](docs/UI-LOCALES.md)。

## 授權與著作權

Copyright (c) 2026 林宏達。拍板採 **GPL-3.0-only**，完整條款見 [LICENSE](LICENSE)。保留 [COPYRIGHT](COPYRIGHT)、[NOTICE](NOTICE)、[第三方告知](THIRD_PARTY_NOTICES.md)、[第三方清單](THIRD_PARTY_LICENSES.json)、[授權全文](LICENSES/)及[對應原始碼提供說明](SOURCE-OFFER.md)。外部引擎、模型權重、媒體素材與雲端服務不因本專案授權而取得使用權。

## English summary

Clapperboard is a Windows film-production workspace with durable jobs, plugins, director controls, media assembly and review. The current v2.4.4 core archive does not bundle Python, external engines or model weights; installation may download dependencies and configure optional integrations. Public source, installed readiness, successful execution and accepted creative output are separate evidence scopes. See the release evidence for the inspected archive and known version differences.
