# 確定性選模與自適應路由

| 項目 | 內容 |
| --- | --- |
| 分類 | 實測（tested） |
| 狀態 | 選用；自適應選模預設關閉，雲端路由需明確設定每日額度 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；本條目無第三方素材。 |

## 問題

同一功能可能有多個模型層級（大小、量化、後端）。靠人工為每個鏡頭挑模型，容易用過大的模型做簡單鏡，或用太小的模型做難鏡。若再讓語言模型決定付費路由，成本與結果都不可重現。

## 原則

選模只用已記錄的特徵，品質與成功率必須是實測值；未量測的層級記為 0.0，過不了品質下限。排序與平手規則固定，難度對應明確的品質下限。雲端路由與每日額度記在既有 SQLite 帳本，超過額度直接拒絕，不自行加值。

## 試過與失敗

先前各階段各自維護品質下限與人工 pin，容易與推薦器不一致。`bf88667` 把多層模型資料、驗證、選模、重複偵測與重用規劃集中成一個純函式模組；自適應膠水以環境旗標預設關閉（`8b0d105`），避免行為在未授權時漂移。雲端額度改為明確設定後才生效。

## 決策

- 特徵記錄包含 kind、license、sha256、硬體需求、已量測的 quality 與 success_rate、支援的後端；schema 驗證失敗即拒絕。
- 難度對應品質下限：simple 0.5、standard 0.7、hard 0.9；未量測層級為 0.0。
- 選模以硬條件過濾後，依品質、成功率、成本與載入時間排序，平手規則固定。
- 鎖定層級（`locked`）不被自動替換；重用規劃只提出可驗證的候選。
- 自適應階段計畫預設關閉；開啟後仍只讀 job 已記錄的候選與硬體資料。
- 每日額度存在 SQLite 帳本，預設 0；超額或狀態未知時拒絕而不是重送。

## 目前狀態

實測。模型層級選擇、重複偵測與重用規劃已有完整單元測試；自適應選模與雲端路由的程式已接上自動產線，但預設關閉，需明確設定才會生效。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。本條目未使用第三方程式碼或文件文字；模型權重不隨 repository 散布。

## 證據

- `production/model_profiles.py:24` 定義品質下限，`production/model_profiles.py:162` 是選模，`production/model_profiles.py:240` 是重複偵測，`production/model_profiles.py:282` 是重用規劃。
- `production/adaptive_router.py:51` 的每日額度預設 0，`production/adaptive_router.py:153` 設定額度，`production/adaptive_router.py:240` 保留額度，`production/adaptive_router.py:588` 是路由入口。
- `production/auto_producer.py:1985` 說明自適應膠水預設關閉，`production/auto_producer.py:2032` 使用選模結果。
- `tests/test_model_profiles.py:89` 驗證硬條件過濾，`tests/test_model_profiles.py:123` 驗證品質下限，`tests/test_model_profiles.py:165` 驗證難鏡不會選到便宜低品質層級。
- `tests/test_adaptive_router.py:37` 驗證簡單鏡留在本機，`tests/test_adaptive_router.py:48` 驗證複雜鏡的雲端路由，`tests/test_adaptive_router.py:81` 驗證並行下不超過每日硬上限，`tests/test_adaptive_router.py:101` 驗證未知狀態阻擋重複送出，`tests/test_adaptive_router.py:201` 驗證 HTTP 往返。
- commits `bf88667`、`8b0d105`、`14e8758`（皆 2026-11-29）。

## 相關

- [內容定址的正規化片段快取](09-segment-cache.md)
- [產物版本、鎖定與寫入圍籬](04-artifact-write-fence.md)
- [影片管線](../../../development/FILM_PIPELINE.md)
- [開發紀錄索引](../README.md)

## English summary

Model tiers are selected from recorded features only: unmeasured quality and success rate stay at 0.0 and can never clear a complexity floor. Ranking and tie-breaks are fixed, locked tiers are never replaced, and redundancy or reuse proposals come from the same pure module. Adaptive routing and cloud quota are recorded in SQLite, default to zero quota, and stay behind opt-in switches so unauthorised spend cannot appear.

