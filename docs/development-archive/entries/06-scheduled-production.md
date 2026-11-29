# 無 Studio 的排程製片鏈

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役（排程觸發與母帶證據屬本機營運資料，不隨原始碼散布） |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；ANIMATION 階段使用已安裝的第三方插件契約，本條目未重製其程式碼或素材。 |

## 問題

要證明 Studio 關閉時仍能產出可播放母帶，不能用手動 `run_all`、既有成品或測試影片代替。來源必須是已核准的唯讀工作區，輸出不得污染正式資料，失敗要留下可讀的失敗收據而不能留下半成品。

## 原則

從唯讀來源清單出發，先驗證已核准的來源雜湊與正式收據，只重新渲染必要階段；所有寫入限制在 `--out-root`。成功才寫母帶與收據，失敗不留母帶；同一來源與版本第二次執行直接 SKIP。

## 試過與失敗

第一版只有 SOURCE／RENDER／AUDIO／ASSEMBLE／QC 五段（`ac93631`），缺少故事、腳本、分鏡與聲音的來源交叉核對。`828738c` 擴充為七階段，加入 provenance 與正式收據資料庫的唯讀核對，並把既有成品重用明確標記為 `reused_approved`。曾考慮在缺少插件時回退 ComfyUI 或核心實作，最後刻意不做，讓缺少插件時直接失敗。

## 決策

- 七個有序階段：STORY、SCRIPT、STORYBOARD、SOUND、ANIMATION、EDIT、QC。
- 前四段只驗證與沿用已核准來源，標記 `reused_approved`；ANIMATION 以已安裝的插件重新渲染，標記 `regenerated`。
- run 目錄由來源 manifest 與 script 版本雜湊決定；成功收據 schema 為 `ls5-scheduled-master/2`，失敗收據同樣保留。
- 母帶必須通過 ffprobe 規格與完整解碼，否則失敗；與已核准母帶比對時記錄 `matched_approved`。
- 刻意不提供 ComfyUI、本機 LLM 或核心替代回退；缺少可用插件即失敗。
- Windows 工作排程包裝只負責工作目錄、UTF-8 與 exit code 傳遞。

## 目前狀態

現役 runner 與排程包裝已進 repository 並有自動化測試；實際的排程觸發紀錄、母帶雜湊與資料庫指紋屬本機營運證據，不在 GitHub 條目內重製。

## 授權與來源

runner 與包裝為本 repository 原創程式碼，GPL-3.0-only。ANIMATION 階段使用的外部插件依其 manifest 與授權執行，未在 repository 散布插件內容或素材。

## 證據

- `tools/scheduled_production.py:7` 說明七階段流程，`tools/scheduled_production.py:93` 列出音訊來源檔，`tools/scheduled_production.py:100` 定義需重用的階段，`tools/scheduled_production.py:379` 的 run 目錄具決定性，`tools/scheduled_production.py:407` 是收據結構檢查。
- `tools/Scheduled-Production.cmd` 是 Windows 工作排程包裝。
- `tests/test_scheduled_production.py:176` 驗證端到端記錄七階段，`tests/test_scheduled_production.py:292` 驗證同版本第二次執行 SKIP，`tests/test_scheduled_production.py:384` 與 `tests/test_scheduled_production.py:402` 驗證 provenance 不符或資料庫衝突時 fail closed，`tests/test_scheduled_production.py:541` 驗證壞收據被拒。
- commits `ac93631`、`828738c`、`47e700c`（皆 2026-11-29）。

## 相關

- [能力派送：插件優先與有界核心回退](03-plugin-dispatch-fallback.md)
- [對白窗口：凍結 cue 與鏡頭容量](05-dialogue-window.md)
- [影片管線](../../../development/FILM_PIPELINE.md)
- [開發紀錄索引](../README.md)

## English summary

A Studio-free runner validates approved source hashes and formal receipts, re-renders only the animation stage through the installed plugin, and assembles a playable master inside its own output root. It records a seven-stage receipt, refuses to leave a master on failure, and exits with SKIP when the same source and script version already produced a valid master. Real scheduled-run evidence stays on the operator machine rather than in the repository.

