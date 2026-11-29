# 對白窗口：凍結 cue 與鏡頭容量

| 項目 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted） |
| 狀態 | 現役 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

佇列清單會把每句對白的時窗凍結進請求，配音 take 再以這個時窗當成長度上限。但凍結時窗是企劃窗，不是鏡頭的物理容量；台詞稍長就會被拒絕或跨到下一鏡，而舊收據仍以凍結值驗證，不能直接改歷史資料。

## 原則

凍結窗保留原樣，另外計算一個以鏡頭容量為準的可接受長度：鏡長（格數換算毫秒）減安全邊距，必要時再套全域上限。落點以鏡尾為錨，讓較長的 take 仍收在鏡內；超過容量就 fail closed，不猜測替代值。

## 試過與失敗

只放大舊的 `limit_ms` 會讓既有 ACCEPTED 收據無法逐位元比對，因此改成保留凍結六欄、另外增記 `window_ms`（`664b159`）。後續發現待處理的 take request 仍只帶舊上限，於是在請求建立時就採用鏡窗（`5c22a4d`）。

## 決策

- 可接受長度＝min（鏡頭容量，設定上限）減安全邊距；邊距預設 100 ms，可設定。
- 時間以 10 ms 網格對齊；同鏡相鄰句不得重疊。
- 落點以鏡尾為錨，允許較凍結 cue 起點更早開聲，確保長 take 不跨鏡。
- 舊 binding 保留凍結值；新的 take 另存 `window_ms`，舊收據照舊可讀。
- 超過容量即拒絕，不自動縮短台詞或延長鏡頭。

## 目前狀態

現役。佇列配音、待處理請求與 recovery 驗證共用同一組窗口函式；測試涵蓋公式、環境設定、鄰句夾擠、尾端錨定、舊收據相容與 fail closed。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。本條目未使用第三方程式碼或文件文字。

## 證據

- `production/dialogue_window.py:1` 說明凍結 cue 與鏡頭容量的差別。
- `production/dialogue_window.py:16` 是邊距環境變數，`production/dialogue_window.py:63` 是邊界計算，`production/dialogue_window.py:80` 是窗口長度，`production/dialogue_window.py:97` 是落點。
- `production/queue_voice.py:14` 匯入窗口函式，`production/queue_voice.py:88` 決定 take 上限，`production/queue_voice.py:109` 建立 binding，`production/queue_voice.py:184` 在準備音訊時套用鏡窗。
- `tests/test_dialogue_window.py:27` 驗證公式，`tests/test_dialogue_window.py:52` 驗證凍結窗不是 take 上限，`tests/test_dialogue_window.py:64` 驗證尾端錨定，`tests/test_dialogue_window.py:76` 驗證舊 binding 只增不變，`tests/test_dialogue_window.py:90` 驗證舊 ACCEPTED 收據仍可讀，`tests/test_dialogue_window.py:167` 驗證待處理請求採用鏡窗。
- commits `664b159`（2026-11-29）與 `5c22a4d`（2026-11-29）。

## 相關

- [產物版本、鎖定與寫入圍籬](04-artifact-write-fence.md)
- [無 Studio 的排程製片鏈](06-scheduled-production.md)
- [影片管線](../../../development/FILM_PIPELINE.md)
- [開發紀錄索引](../README.md)

## English summary

The frozen cue window in a queue request is an editorial plan, not a physical limit. The admissible take length is derived from the real shot capacity minus a configurable safety margin, anchored to the shot tail so longer takes still end inside the shot. Legacy receipts keep matching because the frozen values stay on the binding while new takes record the shot window separately; anything longer than the capacity fails closed.

