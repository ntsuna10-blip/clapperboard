# 確定性核心與執行邊界

| 欄位 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted / current） |
| 狀態 | 逐項見本文證據標記；分類範圍：既有作業、版本與產物控制；延伸平台查核仍是研究 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

可靠製片需要讓同一使用者操作、執行嘗試、產物版本與採納決定可以對帳。檔案存在、程序結束或某個階段顯示完成，都不能單獨代表使用者已取得正確成果。核心應處理可確定的狀態、授權與資料一致性，模型負責需要創意或推理的部分。

## 原則

沿用既有 Operation、Job、Receipt、修訂、租約與資料庫。採納檢查應綁定受驗的實際內容及目前創作修訂；作業取消、外部工作是否終止、費用是否結清和成果是否可採納分別判定。

## 試過與失敗

既有研究指出兩個有條件的反例：外部逾時後立即改走有副作用的回退，可能與仍在執行的原工作重疊；候選路徑相同而內容已變，舊驗收也不再代表新內容。隔離測試與程式碼檢查只支持這些失效條件，沒有證明現役環境已發生重複扣費或正式成果毀損。

## 決策

**IMPLEMENTED｜保留既有持久化與成果控制。** `auto_producer` 保存階段、租約、產物修訂、鎖定、採納與退回狀態；排程器與無 Studio runner 使用既有作業資料及收據。局部修復已有入口，應保護未受影響成果，而非另建佇列或把每次恢復當成新作品。

**PARTIAL｜保護要追到實際寫入者。** 版本比對及寫入圍籬存在，不等於每個外部引擎、原地修改或晚到回應都已覆蓋。檔案替換與 SQLite 提交不是同一交易；租約過期也不保證子程序已停止。修改前應檢查現役呼叫鏈是否已隔離，再補最小缺口。

**PARTIAL｜恢復的粒度與範圍有限。** 歷史排程接續保留已提交階段，不保證恢復模型內部或任意影格進度；單主機程序與鎖的證據也不能擴成跨主機排他性。備份資料庫不會自動包含同一時間點的媒體、插件設定及外部世界。還原較舊備份後，已發布、取消或退役的外部狀態須重新對帳，再決定是否能繼續具副作用的工作；這是恢復設計的條件風險，並非已發生事故。[1]

正式資料未變仍可能留下插件 telemetry 等副作用；長駐服務的啟動退出碼也不能代替持續健康狀態。這些結果應各自記錄，不把一次 CLI 結束概括成整個系統成功或失敗。[2]

**RESEARCH｜不同邊界採用不同的確定性檢查。** 下表是適用條件，並非六組已確認缺陷。

| 邊界 | 必要判斷 | 避免誤用 |
| --- | --- | --- |
| 檔案 | 路徑、實體身分、連結與實際存取範圍 | 全域小寫化或內容雜湊不能取代檔案身分 |
| 子程序 | 執行檔、參數、工作目錄、環境、輸出與相依 DLL | 完整執行檔路徑不代表所有相依項均固定 |
| 時間 | 經過時間、絕對時間、開機基準、睡眠與時區 | 不把單調時鐘值存成跨開機日期 |
| 傳輸 | 來源、轉址、代理、逾時、完整性與格式 | 摘要不取代來源信任；HTTP 成功不證明媒體有效 |
| 媒體命令 | 參數作用域、串流選取、濾鏡與實際解碼 | 不全域強制可能破壞合法素材的嚴格選項 |
| 儲存索引 | 配額、實際可讀內容、監控遺失及裝置變化 | 時戳或目錄項目不保證完整本地內容 |

只有現役路徑適用且缺口可重現時才需要修正。優先使用現有 Python、Windows、HTTP Client 與 FFmpeg 能力，不增加常駐索引或狀態服務。

**RESEARCH｜操作身分與採納權在實際邊界核對。** 同一提交重送保留操作身分與正規化請求摘要；同身分、不同內容回報衝突，明確重新生成則是新意圖。會覆寫共用或正式資料的工作檔，須在合法准入後建立。採納需核對有效租約：即使 token 尚未被替換，已過期也不能直接視為可寫。心跳、程序存活與實際進度是不同觀察；這些是邊界原則，未構成本次並行或正式製片驗收。

## 目前狀態

**UNKNOWN**：公開碼不能證明本機已安裝、排程已續跑、所有寫入路徑均受保護或長期製片可靠。已取得的歷史反例保留版本與適用條件；有效舊成果不因文件整併而失效，真正退役或撤權的成果也不能由恢復與快取重新啟用。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

本次核對公開原始碼及既有測試範圍，沒有執行 Windows 引擎、故障注入或正式製片。對應控制測試存在於公開樹；其存在屬實作證據，不是本次通過收據。

- [`production/auto_producer.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
- [`production/managed_scheduler.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/managed_scheduler.py)
- [`tools/scheduled_production.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tools/scheduled_production.py)
- [`tests/test_auto_producer_control.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_auto_producer_control.py)
- [`tests/test_auto_producer_safe_control.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_auto_producer_safe_control.py)
- [`tests/test_local_repair.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_local_repair.py)

- [Windows 檔名與路徑](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file)
- [Windows 檔案身分](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info)
- [Python subprocess](https://docs.python.org/3/library/subprocess.html)
- [Python time](https://docs.python.org/3/library/time.html)
- [HTTP 摘要的範圍](https://www.rfc-editor.org/rfc/rfc9530.html)
- [FFmpeg 命令列語意](https://ffmpeg.org/ffmpeg.html)

1. [歷史階段接續範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/RESULT-resume-stale-lock.md)、[SQLite 備份範圍](https://www.sqlite.org/backup.html)。
2. [歷史執行與健康對帳](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/OPERATIONAL-RECONCILIATION.md)。

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Reuse durable jobs, receipts, revision checks and artifact controls. Apply deterministic checks at the actual file, process, time, transport and media boundaries. The platform risks described here are conditional research findings, not evidence that every current production path is defective or verified.
