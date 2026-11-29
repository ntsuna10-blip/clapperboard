# 研究與候選能力的隔離

| 項目 | 內容 |
| --- | --- |
| 分類 | 研究（research） |
| 狀態 | 隔離研究；不得進入正式路徑，也不得自動下載或啟用 |
| 驗證日期 | 2026-11-29 |
| 授權 | 本 repository 的清冊與程式碼為 GPL-3.0-only；候選模型權重不散布，授權與來源記錄在清冊條目。 |

## 問題

研究原型與外部候選（3D 生成、升頻、參考生影等）若與正式能力混在同一份清單，使用者與程式都難以分辨哪些可以依賴。完全刪除研究紀錄，又會失去可重現的評估基礎。

## 原則

隔離是資料狀態，不是刪除：研究條目保留名稱、用途、硬體需求、授權與來源，但不得標為正式，也不會被推薦器或下載流程自動採用。要進入正式路徑，必須有端到端驗收與明確授權。

## 試過與失敗

早期把候選直接寫在一般能力清單，正式與研究混在一起，難以判斷能否出貨。`57ed177` 建立共用能力清冊後，`024c404` 補上確定性推薦，研究與候選條目改以 `experimental`、`not_integrated` 與 `candidate` 標記；`901c2a3` 再收斂舊引擎。3D 候選（TRELLIS2、Hunyuan3D、Pixal3D、UniRig、MMGP）維持非正式且不自動下載。

## 決策

- 研究原型標為 `experimental`，隔離候選標為 `not_integrated`，分類為 `research` 或 `candidate`。
- 這些狀態永遠不得為 `formal`；推薦與部署流程只接受正式或選用能力。
- 候選與原型不自動下載、不自動啟用；需要明確授權與來源核對。
- 清冊條目保留 `license` 與 `source` 欄位；模型權重不進 repository。
- 研究結論以清冊狀態呈現，不另建第二份研究清單。

## 目前狀態

隔離中。研究與候選條目可在 `web/capabilities.json` 查到；部署推薦、首次設定與可搜尋清冊共用同一份資料，正式邊界由測試固定。

## 授權與來源

本 repository 的清冊與程式碼為 GPL-3.0-only。各候選模型的授權與官方來源記錄在對應清冊條目的 `license` 與 `source` 欄位（輸出見 `web/capabilities.json`）；repository 不散布模型權重或第三方素材。

## 證據

- `production/capability_catalog.py:8` 說明研究與隔離候選永遠不可能是正式能力。
- `production/capability_catalog.py:468` 是研究原型區段，`production/capability_catalog.py:535` 是隔離研究候選，`production/capability_catalog.py:556` 是候選條目。
- `web/capabilities.json:965` 是研究原型輸出，`web/capabilities.json:1220` 是隔離候選輸出，`web/capabilities.json:1284` 是 3D 候選輸出。
- `tests/test_adaptive_deploy.py:15` 驗證清冊狀態與正式邊界，`tests/test_adaptive_deploy.py:312` 驗證 3D 候選不自動下載。
- `tests/test_encyclopedia.py:34` 驗證可搜尋清冊只讀共用資料且不需要模型。
- `web/encyclopedia.js:1` 是狀態顯示對照表的起點。
- commits `57ed177`、`024c404`、`901c2a3`（皆 2026-11-29）。

## 相關

- [舊引擎與能力的退役收斂](11-retired-engine-capabilities.md)
- [確定性選模與自適應路由](10-model-selection-routing.md)
- [技術百科前端模組](../../../web/encyclopedia.js)
- [開發紀錄索引](../README.md)

## English summary

Research prototypes and isolated candidates keep their name, purpose, hardware, licence and source in the shared catalog, but are never reported as formal and are never downloaded or activated automatically. Promotion requires end-to-end acceptance and explicit authorisation. Candidate model weights stay outside the repository, and each entry keeps its licence and official source in the catalog data.

