# 品質、局部修復與可靠性證據

| 欄位 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted / current） |
| 狀態 | 逐項見本文證據標記；分類範圍：既有技術驗收、產物保護與局部修復 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

品質與可靠性需要回答兩件事：這份作品是否符合要求，以及既有流程能否在明確條件下持續交付。公開程式已有不少保護，但「階段完成」「檔案有效」「內容符合」「導演採納」仍須各自有證據。本文依 `8ebd732` 判讀實作與限制，沒有執行新的製片或故障注入。[1]

## 原則

品質判定對應同一受驗成果、創作要求與修訂。正式入口與使用者交付決定成功範圍；模型分數和替身測試各有用途，不跨越其證據邊界。

## 試過與失敗

一致的失敗收據仍可能不符合正式交付，等待重拍也不能稱為修復完成。既有研究使用隔離案例揭露這些語意邊界，沒有證明每份現役作品均有同樣缺陷。


歷史聲音案例提供明確反例：舊 VoxCPM2 adapter 曾把 48 kHz 波形標為 16 kHz，造成約三倍慢速，仍得到當時的技術 PASS；後續 1.1.1 已修正。這支持「回報與 WAV 標頭自洽，仍需核對實際來源及時長」的結論，不代表現役仍有相同錯誤。[7]

歷史 2.4.0 也同時記錄技術 PASS 與導演固定鏡長未落實，2.4.1 才記錄特定路徑不再延長鏡頭。版本差異見 [變更紀錄](../../../CHANGELOG.md)；同一技術分數不能跨版本代替創作限制的驗收。

## 決策

**IMPLEMENTED｜已有技術驗收與成果保護。** 交付檢查涵蓋影片流、完整解碼、幀率、時長、音訊樣本及色彩；完成成果會再核對收據與檔案。版本比對、租約與產物圍籬則阻止過期寫入覆蓋使用者採納。這些應保留並復用，不能因仍有缺口就另造品質或修復系統。[1][2]

**PARTIAL｜技術 PASS 的涵蓋範圍有限。** `delivery_checks` 將靜音與疑似停格列為觀察資訊，未依內容要求拒絕。解碼樣本數又以 16 位元純量計數；若未同時核對取樣率與聲道，不能當作每聲道時間長度。合法留白不該一律失敗，必要對白消失也不該只靠音軌存在通過。技術判定、內容符合與藝術採納應指向同一母帶及創作修訂，缺證據時保持未知。[1]

**PARTIAL｜收據一致尚非驗收通過。** `delivery_receipt_problems` 會重新計算判定，但未直接拒絕重新計算的失敗；舊格式相容與版本化比對亦可能只確認記錄一致。既有研究以隔離合成案例呈現此邊界，並未在現役成片重現。最小修正方向是讓適用的必要檢查與記錄內容自洽，不把所有歷史收據或有意黑場一律作廢。[1]

**IMPLEMENTED／PARTIAL｜局部修復已有入口，完成語意須精確。** `story_repair` 可定位已確認鏡頭、保存替換選擇，再於條件齊備時組裝；等待重拍或選片已存，都不是新母帶已修好。該視覺修復路徑刻意保留原聲，不應拿來關閉聲音缺陷。修復完成必須回到原症狀驗證，並確認未受影響素材與接點。[3]

**PARTIAL｜同一 schema 不代表同一驗收集合。** 新生成語音與預先核准音訊的契約不同，後者的 ASR 可是 advisory；排程與 new-work 也有不同必要檢查及時長語意。統一證據呈現時應保留這些範圍，不把所有入口直接套用相同硬門檻。[8]

**PARTIAL｜文字正規化可能先丟失語意。** 公開 `text_similarity` 使用字母數字過濾，小數點可能消失，使數值不同的台詞得到相同正規化文字。距離指標無法恢復先前刪掉的資訊；原始台詞、ASR 文字、正規化政策與人工聽驗應保留各自作用。這是字串邊界反例，不是已確認的現役配音事故。[9]

**PARTIAL｜選配觀察器不等於必要門檻。** 一致性觀察預設關閉，開啟後亦可能記錄錯誤而繼續；這是現有觀察用途，不能直接宣稱已強制通過。必要品質失敗應限制受影響成果的採納，選配檢查缺席則保留原因，避免擴大成無關作品的永久阻擋。[2]

**PARTIAL｜經驗紀錄不自動成為品質事實。** 現有階段經驗把執行的 `ok` 記入 `qc_passed`，修復建議也可能在僅構造提示詞時標示 `used_ai`；欄位名稱不能證明已執行品質驗收或推論。策略與修復規則晉升須引用同一成果的實際執行、適用驗收及原症狀複驗，保留作用域與撤回關係。選配旗標未啟用時，不宣稱這些能力已在日常生效；本次未證明現役經驗庫已受污染。[10]

## 目前狀態

**RESEARCH**：回歸應檢查可反駁的不變量，例如移除必要證據不能提升狀態、換了受驗成果不能繼承舊採納、未知副作用不能自動當成功、未改動鎖定來源保持不變。受控替身適合驗契約，實際作品仍要經正式入口檢查；無須為此全面重跑或新增測試平台。

品質診斷應定位具體區段：角色漂移、道具消失、動作未完成、閃爍、錯讀、遮蔽或因果不清。模型分數是輔助資訊，不能取代意圖；固定鏡頭、黑場與重複母題可能是合法創作選擇。

音訊指標需對應實際交付編碼、有效量測窗口與內容類型；無有效量測標為不可量測，不能填零。短素材的低響度範圍（LRA）或語音評分，不能直接當作音樂品質裁決；完整成片的響度及峰值仍可按適用條件量測。研究參照 [EBU 短節目響度適用範圍](https://tech.ebu.ch/docs/r/r128s1v3_0.pdf)，未將廣播目標當成所有交付平台的通用門檻。

**UNKNOWN**：公開資料不足以證明跨環境、路由、作品類型及長期觀察期的可靠性。效益應以相同需求下被採納成果的完整成本比較，包含載入、候選、退件、重試與人工處理。新的反例應縮限相應宣稱，不抹去有效歷史成果；取得足夠的局部證據後即停止非必要驗證。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

公開測試涵蓋產物鎖定、過期修訂、完成後再驗證及局部修復；歷史驗收矩陣也明確區分工程成果與自主新作、長期可靠性。測試與歷史報告均有適用版本，本文不把其總數或退出碼轉換成目前整體 **VERIFIED**。[4][5]

- [`production/review_video_qc.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/review_video_qc.py)
- [`production/auto_producer.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
- [`production/story_repair.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/story_repair.py)
- [`tests/test_story_repair.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_story_repair.py)
- [`tests/test_auto_producer_control.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_auto_producer_control.py)

1. [交付判定與收據再驗證](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/review_video_qc.py)
2. [產物圍籬、完成再驗與一致性觀察](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
3. [局部視覺修復](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/story_repair.py)
4. [產物控制測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_auto_producer_control.py)、[完成成果再驗測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_auto_producer.py)、[局部修復測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_story_repair.py)
5. [歷史驗收矩陣及未證明範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/FINAL-ACCEPTANCE-MATRIX.md)

7. [歷史聲音速度與 gate 反例](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/RESULT-voice-sanity-gate.md)
8. [排程音訊契約的適用範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/RESULT-scheduled-voice-verdict.md)
9. [文字比較](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/text_similarity.py)、[鎖定對白檢查](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/locked_dialogue_review.py)。

10. [階段經驗欄位來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)、[修復建議的回報範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/repair_assistant.py)。

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Existing delivery checks, artifact fences and local repair paths provide useful engineering safeguards. Technical pass, receipt consistency, content fulfillment and creative acceptance remain distinct. Observer errors and intermediate repair statuses must not become success claims. Reliability requires scoped evidence from actual accepted work, including relevant failures and full production cost; long-term coverage is currently unknown.
