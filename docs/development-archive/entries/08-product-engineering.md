# 產品操作、安裝與公開契約

| 欄位 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted / current） |
| 狀態 | 逐項見本文證據標記；分類範圍：既有 Studio、API、語系與發行文件 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

公開能力宣稱應能追到實際入口、適用版本與使用者取得的成果。一般使用者需要知道能否使用、缺少什麼、如何補齊、目前正在處理什麼及最後拿到什麼，不需要閱讀內部代理指令或研究計數。

## 原則

延續原生 HTML、CSS、JavaScript 與正式十語規範；修復資料遺失、重送、假進度及失去控制權的具體斷點，優先於介面裝飾。不更換前端框架，也不把工程證據層級直接塞入普通操作畫面。

## 試過與失敗

v2.4.4 核心發行包沒有內附 Python runtime；舊 README 的完全離線可攜安裝敘述不適用。另一個反例是 HTTP 202 只表示請求受理，不能直接顯示已暫停或已停止。公開 API 契約的歷史 OK 註記亦不等於本次已透過瀏覽器走完使用流程。

## 決策

**IMPLEMENTED／PARTIAL｜已有正式入口，接線須按版本核對。** Studio、API、插件中心、首次啟動、製作控制及成果入口都有原生實作。保存與重試應使用原操作身分、保持輸入、尊重修訂衝突；背景更新不能無條件蓋掉使用者編輯。核心狀態與查詢失敗分開，頁面重開後回到同一持久化工作。前端缺口只在現役正式入口重現後才列為需修。

**IMPLEMENTED｜十語資料管線保留。** 翻譯目錄有共同來源、鍵集合、佔位符與回退檢查。目錄結構完整不表示每句譯文已經母語審閱；公開開發文件以繁體中文為主、保留短英文摘要，不大量複製全文。

**VERIFIED｜本次只驗證了發行包身分與內容清單。** 實際下載 v2.4.4 核心 ZIP，計算摘要並檢查 manifest、安裝與啟動腳本；包內 `runtime_bundled=false`、`models_bundled=false`。詳細雜湊與範圍在發行證據頁。這不是 Windows 安裝或製片驗收。

**PARTIAL｜版本身分存在可見落差。** 公開標籤及核心 manifest 為 2.4.4，但基準原始碼的 `production/release.json` 仍是 2.4.3；安裝包亦有來源匯出與附加啟動器。文件應分別呈現標籤、manifest、原碼與實際安裝回報，不把其中一項改名成另一項。本次未改版本程式或重建發行包。

**PARTIAL｜更新與回滾有作用域。** 早期流程曾只切應用版本而保留舊更新控制器，後續遷移另驗控制檔、manifest 與 runtime 相容性。回滾可能保留相容插件及使用者資料，不等於整個環境倒退；程序終止恢復也不是斷電驗收。這是歷史限制，並非要求現役版本執行舊遷移工具。[1]

**RESEARCH｜證據可復用，但有效性要有作用域。** 能力宣告、可用、就緒、已執行、已交付、已驗收與可靠性是不同層級，不是必然逐級前進的單一狀態機。版本、模型、環境、授權、依賴或受驗成果改變，只重評受影響的證據；沒有新證據時據實呈現未知，而非全系統重新測試或沿用過期成功。

**RESEARCH｜授權對應同一部署計畫。** 確認綁定操作者看過的計畫及摘要；來源、下載項目、模型、費用或權限實質變更時，依既有有效授權重新對帳，不能重算另一份計畫後沿用原確認。選配元件不足只限制相關工作。公開預設缺下載來源時會回報 `source_required`；這個條件風險不等於已發生未授權下載，也不要求重問仍有效的授權。[3]

**RESEARCH｜營運承諾對到實際履約。** 排程存活、列出接續候選、取得工作、推進與交付分開取證；每日目標或緩衝設定存在，不證明決策已使用。履約統計以受理且到期的承諾為口徑，保留阻擋、失敗與撤回原因，使用完成事件及明確業務時區，不能把最近更新當新交付。休眠或關閉程序的安全判定須看相關受管工作與外部結果，不能只看單一鎖消失。[4]

**RESEARCH｜發布綁定同一成果與目的地。** 發布對應已採納母帶的身分、修訂、授權及指定帳號／頻道。上傳、遠端處理、排程設定與實際時間／可見性各有證據，不能只以設定成功宣告履約；過期的排程時間也須依服務語意處理。未知結果先查原外部識別。本機交付未包含發布時，不因缺發布回執判失敗；本文未操作任何發布帳戶。[5]

**RESEARCH｜一般操作與交換保留實際限制。** 鍵盤、焦點及狀態通知需實際操作，自動掃描不代表完整無障礙驗收；效能比較使用相同負載的可用時間、輸入及預覽延遲。追蹤資料可能含作品、DOM、網路與路徑，只保留必要範圍並對到操作收據。劇本或時間線交換依真實需求採用，核對文字、媒體引用、時間範圍、版本與不支援特性；匯入以差異及採納處理，不直接覆蓋正式資料，也不保證所有效果無損往返。

## 目前狀態

**UNKNOWN**：未取得私人現役工作樹、完整對話匯出與正式 Windows 安裝收據；不能宣稱已盤點所有歷史或已改善現場製片。既有公開建置工具仍缺部分發行輸入；文件與發行掃描規則可驗的結果和受阻項目分開記錄。普通使用流程的無障礙、效能及藝術成效需相同環境的實際驗收。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

原碼、發行 asset 內容、文件結構與相對連結提供不同證據。版本包的可下載性或摘要相符，不替代執行與使用者驗收；詳細本次範圍見 RELEASE-EVIDENCE。

歷史驗收指出，測具版本與 fixture 應來自受測候選；孤兒程序造成的測具失敗不能直接判為產品缺陷，拒絕刪除仍在使用的檔案也可能是正確防護。原碼入口、包裝入口、乾淨環境，以及 payload 和含測試樣本的整樹掃描應分別記錄。[2]

- [`studio.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/studio.py)
- [`onboarding.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/onboarding.py)
- [`web/auto-production.js`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/web/auto-production.js)
- [`web/plugins.js`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/web/plugins.js)
- [`i18n.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/i18n.py)
- [`production/release.json`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/release.json)
- [`production/execution_phase.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/execution_phase.py)
- [`docs/FRONTEND-API-CONTRACT.md`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/docs/FRONTEND-API-CONTRACT.md)
- [`tests/test_frontend_api_contract.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_frontend_api_contract.py)
- [`tests/test_i18n.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_i18n.py)

- [公開 v2.4.4 發行](https://github.com/ntsuna10-blip/clapperboard/releases/tag/v2.4.4)
- [以使用者角度監測系統](https://sre.google/sre-book/monitoring-distributed-systems/)
- [服務目標的範圍](https://sre.google/workbook/implementing-slos/)

1. [歷史安裝控制器遷移](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/RESULT-migration.md)、[更新與回滾範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/UPDATE-ROLLBACK-ACCEPTANCE.md)。
2. [歷史測具與環境限制](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/ACCEPTANCE-100-v214.md)。

3. [首次啟動的確認與下載分支](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/onboarding.py)、[既有部署同意紀錄](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/adaptive_deploy.py)。
4. [排程決策](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/managed_scheduler.py)、[背景工作者](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/headless_story_worker.py)。
5. [發布與遠端狀態處理](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/youtube_publisher.py)、[YouTube 影片狀態欄位](https://developers.google.com/youtube/v3/docs/videos)。

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Keep the existing Studio, API and localization contracts. Align public claims with the actual version, installer and user-visible outcome. The current core archive was inspected and hashed, but no Windows installation or film acceptance was performed. Evidence must retain scope and may be reused only while its dependencies remain valid.
