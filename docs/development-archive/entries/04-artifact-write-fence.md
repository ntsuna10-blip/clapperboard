# 產物版本、鎖定與寫入圍籬

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

自動產線會逐階段重算並覆寫產物。人類鎖定或採用的版本若被下一輪重算蓋掉，等於失去控制；並行 runner 與人類操作同時寫入時，較晚的寫入者也可能蓋掉較新的決定。

## 原則

每個產物都有 revision 與 lock／adopt／reject 狀態。寫入必須帶預期的 revision 與 runner token；版本不符時拒絕並回報目前 revision，而不是默默覆寫。被退回的產物先隔離再重算，只失效真正受影響的下游階段。

## 試過與失敗

先有 runner 租約（token 加到期時間）處理同一工作的佔用，但人類動作與 runner 寫入仍會交錯。`5d143b7` 加入 `job_revision` CAS 與產物圍籬，鎖定中的產物被覆寫時還原、拒絕的產物先移到隔離區再重算。租約衝突原本回一般錯誤，`e624534` 起統一映射為 HTTP 409 並附上目前 revision。

## 決策

- 控制狀態存在既有 `auto_jobs_v1` 列的附加 JSON（`artifact_control_json`、`job_revision`），不新增資料表。
- 舊資料列視為 revision 0、未鎖定，行為與加入控制前相同。
- 寫入需比對 `expected_revision`；不符時拒絕並回目前 revision。
- runner 每次寫入都要通過租約檢查；租約衝突回 409，不重送。
- 被鎖定的產物不得被自動重算覆寫；被拒絕的產物先隔離再重算。

## 目前狀態

現役。自動產片面板的產物鎖定、採用、退回與重算路徑都經此圍籬；已完成產物在 L0 修復前也會先驗證，避免修復動作蓋掉有效成果。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。本條目未使用第三方程式碼或文件文字。

## 證據

- `production/auto_producer.py:90` 說明控制狀態存在既有資料列的附加 JSON。
- `production/auto_producer.py:485` 是控制與圍籬區段，`production/auto_producer.py:589` 是 revision 前進規則，`production/auto_producer.py:612` 是 `_ArtifactFence`，`production/auto_producer.py:857` 是退回後的隔離，`production/auto_producer.py:2260` 在作業執行時建立圍籬。
- `comfy_artifact.py:93` 是完成影片的驗證，`comfy_artifact.py:119` 是登記，`comfy_artifact.py:141` 是已完成產物的重用判定。
- `tests/test_auto_producer_control.py:115` 驗證鎖定不被覆寫、`tests/test_auto_producer_control.py:171` 驗證過期 revision 回 409、`tests/test_auto_producer_control.py:256` 驗證人類動作後舊 runner 失效、`tests/test_auto_producer_control.py:277` 驗證鎖定產物被寫入時還原。
- `tests/test_core_reliability_fixes.py:152` 驗證租約互斥，`tests/test_core_reliability_fixes.py:335` 驗證租約衝突映射為 HTTP 409。
- commits `5d143b7`、`e624534`、`854eb7a`（皆 2026-11-29）。

## 相關

- [能力派送：插件優先與有界核心回退](03-plugin-dispatch-fallback.md)
- [內容定址的正規化片段快取](09-segment-cache.md)
- [影片管線](../../../development/FILM_PIPELINE.md)
- [開發紀錄索引](../README.md)

## English summary

Every generated artifact carries a revision plus a lock, adopt or reject state stored in the existing job row. Writes must present the expected revision and a valid runner lease; stale writers receive 409 with the current revision instead of silently overwriting a human decision. Locked artifacts are restored if a stage tries to replace them, and rejected artifacts are quarantined before recomputation.

