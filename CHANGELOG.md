# Changelog / 變更紀錄

本檔記錄公開發行與公開原始碼的變更。發行包的建置證據另見 RELEASE-EVIDENCE.md 與 GitHub Release notes。

## 2.1.0 — 公開原始碼（來源 commit f26367d）

公開原始碼對應 Clapperboard 2.1.0 發行。來源 commit 為 f26367d（2026-11-30），產品版本 2.1.0；最終候選為 2.1.0-release-20261201f（來源 f26367d，隱私清理後重建；ZIP SHA-256 3ccccefe3f028764975247724beecc6b1b18bffe2dd313fcfe77a63ddf31a7ec、114,310,641 bytes、2094 members）。candidate e 含私有頻道標籤，已作廢，不得發布。

### Added

- 可攜自含發行契約：ZIP 內附 CPython 3.14.10 embeddable、31 個固定版本 Python wheels、FFmpeg 9.0.2 GPL 子集，以及 bundled npr.illustration 1.2.0 能力插件（4 檔，GPL-3.0-only，安裝時 bootstrap 至 data/plugins）；per-user 安裝，不需管理員、系統 Python 或安裝時網路。
- Install.cmd、Start.cmd、Uninstall.cmd、update.cmd 與 bin/clapperboard.py 控制工具；安裝時逐檔驗證，卸載預設保留資料，更新與回滾以原子切換版本指標。
- 插件中心：plugin registry/host/deps/dispatch/recommend，安裝、啟用、更新、回滾與移除本機插件。
- 資源庫、模型設定檔、修復助手、About 與 Plugins 介面；十語教學目錄。
- 安全控制：階段邊界暫停／取消、鎖定產物非致命、creative card 綁定與 A/B 證據（creative_binding、auto_producer 控制）。
- 每日產線監看（daily_production）與前端 API 契約盤點（docs/FRONTEND-API-CONTRACT.md）。
- 發行工具鏈與排除掃描器（tools/release/）；確定性來源快照與建置紀錄。

### Changed

- 發行身分：產品版本 2.1.0；發行 epoch 2026-12-01T00:00:00+08:00；產品名稱 拍板 / Clapperboard；授權 GPL-3.0-only；作者林宏達。
- 媒體工具路徑改由已安裝應用根與內附 runtime 解析，不再依賴建置機器的開發路徑。
- 十語 UI 目錄由修補後來源重新產生；本公開樹與最終候選同為 1475 keys（新增鍵以來源翻譯補齊）。
- 正式執行閘門在發行版改讀資料目錄的 execution-policy.json；沒有政策檔時預設阻擋。

### Fixed

- 後端可靠性：crash recovery、schema migration 與 plugin timeout 修正。
- 前端 round 2：插件資源列、本地化 onboarding 階段、成功 chip、零上限費用提示、sticky dialog header。
- anti-slop 81–110 主品質稽核整合與 creative-card A/B 證據；new-work runner 的 plugin-bootstrap provenance 與 WAL checkpoint。
- 對白窗口依實際鏡頭長度上限；human artifact lock/adopt/reject 加入 token/revision 寫入圍籬；pending take 採用鏡頭窗口。
- 確定性核心：統一交付判定（ls5-delivery-verdict/1）、BT.709 交付色彩標記、持久順序不變量（PERSISTED_ORDER_INVALID）。
- 首次啟動缺陷 D1–D8 與資源庫、推薦與標籤的 D5–D7 驗收缺陷修正。

### Removed

- 私人製作產線、私有故事正典、鎖定對白與時序表、頻道與帳號識別資料不進入公開原始碼與發行包。
- 三個已退役模組（voai.py、voai_trials.py、comfy_workflow_studio.py）與其前端資源移除。
- 發行包不再需要外部 wheelhouse 或系統 Python。

### Known limitations

- 乾淨 Windows（Windows Sandbox／標準使用者）驗收未執行；現有 100 輪 Studio UI smoke 為 dev-env（非乾淨 Windows）。
- 雲端 E2E 未驗證：本機儲存的 OpenAI 金鑰無效（HTTP 401 KEY_REJECTED），未產生費用。
- CREATIVE／AUTONOMY 創作文本生成為 BLOCKED：無可授權的生產模型來源；需使用者提供有效金鑰或授權模型安裝。
- 未包含模型權重、ComfyUI 或 llama.cpp 引擎；GPU 生成與模型下載需另行安裝與驗收。
- 未簽章：Windows 會顯示未簽章警告。
- 私有 lazy import 的兩個模組（storyboard_handoff.py、production/locked_dialogue_review.py）在呼叫私有產線功能時不支援；公開樹未包含那些私有模組。

## 2.0.2 — 歷史 MIT 授權終點

v2.0.2 以前以 MIT 授權發布；該授權不因後續 GPL-3.0-only 而撤回，原文保留於 LICENSES/LS5-through-v2.0.2-MIT.txt。

## 2.0.0-rc.3 — 2026-11-29（已被 2.1.0 取代）

以外部 Python 3.14 與 wheelhouse 安裝的發行候選；私有對白自發行包移除，十語目錄重新產生。
