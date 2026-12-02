# 聲畫製作、時間與引擎交接

| 欄位 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted / current） |
| 狀態 | 逐項見本文證據標記；分類範圍：既有時間窗、聲音檢查與組裝路徑 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

聲畫製作的關鍵是讓核准的角色、動作、聲源與時間安排完整抵達交付母帶。上游模型支援音畫生成、檔案帶有音軌，或畫面符合尺寸，都不足以單獨證明作品已符合要求。本文的實作判讀限定公開基準 `8ebd732`，不代替現役環境或私人母帶驗收。[1]

## 原則

尊重鎖定的導演時間軸，保留必要表演與核准留白。來源音訊、混音意圖與母帶實際聲音要有可追溯關係；引擎由使用者選配。

## 試過與失敗

公開組裝路徑可移除來源片段音訊再重建混音；若必要聲源未明示納入重建，技術有效的影片仍可能缺聲。這是條件風險，本文沒有重新播放現役母帶來判定事故。

## 決策

**IMPLEMENTED／PARTIAL｜時間窗與實際播放需分別核對。** `dialogue_window` 保護凍結企劃 cue、鏡頭容量、邊距及相鄰對白，並保留舊收據值。但 cue 可採發聲長度，混音仍延後播放完整 WAV；標記未超窗不代表實際聲音都在窗內。這些是既有毫秒網格機制，不等於全鏈已達樣本精度。[1][2]

**PARTIAL｜來源音訊到母帶仍需明示採用。** 公開 H3 graph 把音訊解碼接入影片輸出；畫面組裝卻會移除片段音訊，再從獨立對白與配樂重建 soundtrack。聲畫分離本身合理，但若本案需要的原生聲音未進入重建混音，就可能遺失。這是可定位的條件風險；尚不能據一行去音參數判定現役案例的根因。[1][3]

**IMPLEMENTED／PARTIAL｜混音控制需確認作用範圍。** 已有取樣率、音長、時間窗及選配語音辨識，也有配樂降音與響度處理；但音樂路徑的末端 0.15 秒淡出位於對白合流之後，該區間若有台詞也會受影響。辨識分數、非零波形或響度合格不能證明沒有漏句、錯讀或遮蔽；必要對白、非語言聲音及核准留白應分開聽驗，辨識不可用則保留未知。[4]

**PARTIAL｜引擎名稱不能代替實作範圍。** 目前 `blender.npr-scene` 0.4.0 提供固定場景與有限攝影、動作控制，採 Workbench 及固定原生尺寸；不代表支援任意場景或完整物理材質。原生影片轉成較短交付窗時，必要動作也可能落在裁切外。應依實際採用視窗檢查事件，而非擅自延長鎖定鏡頭。[1][5]

**PARTIAL｜輸出規格可能縮減上游能力。** 公開混音與母帶路徑採單聲道；上游立體聲能力不能直接寫成已交付的空間聲音。合法單聲道作品可以符合需求，只有明示的聲道或空間事件要求未達時才構成缺口。[1][4]

**RESEARCH｜媒體表示與實際效果分開。** 來源色彩編碼、線性工作空間、創作 Look、顯示／檢視轉換與輸出各有責任；原色、傳遞函數、矩陣及範圍不能互換，改標籤不等於轉換畫素。已烘焙的檢視轉換不重套，輸入編碼未知的 LUT 不直接套用。共用技術基準仍容許逐鏡曝光、白平衡及情緒差異；攝影意圖須連同感光面、比例、機位與實際可見結果核對，不能只看焦距毫米數。這些是交接原則，不表示現有 adapter 已支援全部控制。

尺寸與總長正確仍不能證明原生細節、比例或聲畫事件對齊；按支援格式核對實際轉換、時間戳與首中尾事件。未受影響原件可保持雜湊，重混、封裝或編碼的衍生母帶則需確認修改確實進入交付。整片不必逐位元相同，應變卻未變也可能是舊快取。

**RESEARCH｜確定性重判需要相關輸入改變。** 固定台詞、自然表演與鏡長可能無法同時滿足；有效輸入不變，重跑同一音窗判定不會產生新解。有效輸入包含 WAV、語音區間量測、台詞映射、計畫及計算參數，修正量測也可能允許重評，不必一律重生語音。正確阻擋不授權截句或延長鎖定鏡頭，也不永久禁止合法重試。既有重試有界，不能把無資訊增益的重試誤稱為無限迴圈。

## 目前狀態

**RESEARCH｜以共同時間原點保存表演。** 從累計影格換算音訊邊界，避免逐鏡取整；24fps、48kHz 每格是每聲道 2,000 個樣本，但音樂事件不必落在影片格線。原始來源、必要表演、停頓、技術補白與效果尾響分別處理。保留原素材，只修必要語句、混音或片段；有狀態的效果須保留接續情境，不以強制加速、截尾或延長鎖定鏡頭製造表面達標。

**RESEARCH｜音樂意圖、可執行配方與實際證據分開。** 沿用既有來源、混音與採納機制，保存要求值、生效值與觀察結果；中斷恢復仍應使用同一已採納聲源與配方。樂譜、演奏事件與音訊各有權威，不要求所有音樂轉譜。候選在同片、同對白、等響度下試聽，缺口才引入新模型。[4]

**UNKNOWN**：現役完整聲源傳遞、角色聲線及表演品質仍需同版本作品證據。使用者決定引擎與第三方依賴；ComfyUI、Blender 的正式支援屬現役政策，公開清冊中的舊退役規則須另行對帳。此文件不強裝引擎、不切換使用者指定路由，也不宣稱上述落差已修復。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

公開測試涵蓋對白窗公式、舊收據相容、超窗拒絕、配音規格與 Blender 依請求長度渲染。這些支持各自的工程邊界；歷史技術 PASS 不會自動成為目前母帶的內容或表演採納。本次未重新生成、播放或解碼正式作品，因此不新增 **VERIFIED** 聲畫結論。[6]

- [`production/dialogue_window.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/dialogue_window.py)
- [`production/auto_producer.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
- [`production/output_sanity.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/output_sanity.py)
- [`production/series_music.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/series_music.py)
- [`tests/test_dialogue_window.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_dialogue_window.py)

1. [畫面、聲音與母帶組裝](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
2. [對白窗口](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/dialogue_window.py)
3. [H3 工作流圖](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/comfy_h3.py)
4. [音訊檢查](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/output_sanity.py)、[音樂混音](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/series_music.py)
5. [Blender 適配器](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/plugins/blender.npr-scene/0.4.0/adapter.py)、[場景與渲染設定](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/plugins/blender.npr-scene/0.4.0/scene.py)
6. [對白窗測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_dialogue_window.py)、[音訊檢查測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_output_sanity_gate.py)、[Blender 時長測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_blender_scene_duration.py)

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

The public baseline contains dialogue-window guards, audio checks and deterministic mixing. Native clip audio, applied render settings and delivery channel layout still require explicit evidence at each handoff. Technical validity does not establish intelligible dialogue or accepted performance. Current support policy keeps ComfyUI and Blender optional; historical catalog restrictions are an acknowledged code-policy mismatch.
