# 導演意圖與創作採納

| 欄位 | 內容 |
| --- | --- |
| 分類 | 研究（research / isolated） |
| 狀態 | 逐項見本文證據標記；分類範圍：完整創作意圖與成片一致性的深化研究 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

拍板的導演能力應以「創作要求是否到達實際成片」衡量。故事結構有效、參數成功傳送、畫面有所改變，分別回答不同問題。使用者保有最高控制權；導演決策承接角色、表演、構圖、聲音及採納，核心負責可靠執行與來源核對。本文依公開基準 `8ebd732` 分開說明已實作部分與待驗設計。[1]

## 原則

使用者的創作修訂與採納是權威。規劃、參數投影、實際演出及藝術品質分開取證，復用現有導演契約與成果控制。

## 試過與失敗

歷史替身 adapter 的內容包案例支持接線而非藝術改善；目前程式中的名稱雜湊也不是已讀取視覺資產的證據。以下將實作事實、條件反例與研究候選分開。

## 決策

**IMPLEMENTED｜已有結構化導演契約。** `DirectorPlan` 保存劇本來源、資產引用、風格範圍及逐鏡目的、焦段、運鏡、光線、時長、出入畫和對白；驗證器檢查重複識別、缺失引用與風格越界。`creative_binding` 再依階段白名單投影到插件請求。這條既有管線應繼續復用，無須另建創作核心。[1][2]

**IMPLEMENTED｜明示意圖已有優先規則。** 新作規劃只在故事未提供風格時讀取內容包；明示風格優先於包內預設。產物控制另有版本比對、鎖定、採納與退回機制。兩者分別保護規劃輸入和已產生的成果，不能只靠提示詞要求下游「記得尊重」。[3][4]

**IMPLEMENTED／PARTIAL｜已有文字層的系列延續。** `series_state` 檢查重複標題、文字相似度及角色／道具規則，可復用已接受作品的風格與音色設定，並記錄有意重複的例外。這些既有規則不等於成片視覺連續性或故事因果已通過驗收。[8]

內容包曾因規劃仍採預設鏡長而拒絕較長故事；後續歷史修補讓規劃與驗證共用有效風格，保存調整前後時長及理由。原報告仍保留小於 4 秒上限與計畫或既有收據重建的邊界；一般案例通過不能擴成所有風格範圍均已驗收。[9]

**PARTIAL｜參數接線仍可能損失語意。** `clips_performance` 在沒有支援的明示強度詞時，依對白字數與動作子句比例推導振幅；無台詞的克制表演可能被投影成較強動作。`stage_block` 對缺少資料與部分解析失敗都回傳空值，也不足以說明要求如何消失。這是編譯規則的限制，並非已看過成片而判定表演失敗。[2]

**PARTIAL｜故事概念尚不等於已採納視覺資產。** `build_director_plan` 的新作路徑可用角色名稱產生規劃雜湊，並先引用第一個角色；這不等於讀取了角色圖片。既有導演橋接另有檢查採納素材內容的路徑，應按實際入口辨識證據，不能把整個系統一概稱為沒有資產驗證。[1][3]

**PARTIAL｜有影響不等於有改善。** 插件效果帳本區分安裝、載入、調用與效果；創意 A/B 的位元或平均色值差異只證明輸出改變。無回退調用則只證明執行完成。確定性用途發掘也依既有能力、角色與替代宣告解析，尚不能據此宣稱會自行推導並驗證全新創作用途。[5]

## 目前狀態

**RESEARCH｜逐項保存要求的消費結果。** 沿既有契約記錄要求來源、必要限制、實際參數及「確實支援／近似實現／未支援／未知」，另留語意損失與採納理由。必要要求無法實現時，應提出可審查的取捨，不能用呼叫成功補成創作成功。

**RESEARCH｜連續性需分開預期、觀察與採納。** 劇本安排道具移位，不表示成片已演出該事件；不可見也不等於不存在。資產衍生依賴與故事狀態因果應分開追蹤，修改後需要重新評估的鏡頭可能多於需要重生的鏡頭。分鏡、灰模與暫配音先回答各自風險，不代替最終表演驗收；固定鏡頭、停頓及重複母題仍保有創作空間。

**UNKNOWN**：目前公開資料不足以證明每次正式製作都保留了完整導演意圖。需要同一創作修訂的實際輸入、插件套用參數、可播放成果與導演採納共同支持，才可在該範圍標為 **VERIFIED**。第三方能力由使用者選配；支援某引擎不等於要求每部作品使用它。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

歷史後續亦記錄過真實內容包、語音、NPR、Blender 與 ASR 的本機 host 整合及 A/B 母帶差異；這比早期替身測試多了實際執行與輸出改變證據，但仍不等於藝術改善。當時安裝包另只驗 API 與 payload，不能把 host 製片移作安裝包端到端驗收；本次未重跑。[7]

公開碼提供契約、內容包消費與效果歸因的可檢查實作。歷史內容包報告明示使用替身媒體 adapter：請求及來源可追溯，母帶卻可能完全相同。因此該報告支持接線證據，不支持藝術改善；本次亦未重跑實機或套用舊版本的驗收結論。[6]

- [`production/director_bridge.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/director_bridge.py)
- [`production/creative_binding.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/creative_binding.py)
- [`tools/new_work_production.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tools/new_work_production.py)
- [`production/plugin_effects.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_effects.py)

1. [導演契約與採納來源檢查](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/director_bridge.py)
2. [創作意圖的階段投影](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/creative_binding.py)
3. [新作規劃及內容來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tools/new_work_production.py)
4. [產物版本與寫入圍籬](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
5. [效果證據規則](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_effects.py)、[能力發掘](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/capability_catalog.py)
6. [歷史內容包接線報告及限制](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/RESULT-content-pack-consumer.md)

7. [歷史真實插件整合與包型限制](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md)
8. [既有系列狀態](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tools/series_state.py)、[歷史系列驗收範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/SERIES-CONTINUITY-EVIDENCE.md)。
9. [內容包鏡長修補與限制](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/RESULT-content-pack-clamp.md)。

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

The public baseline implements typed director plans, stage-specific creative binding and evidence of plugin use. These establish execution and provenance, not artistic success. Some parameter mappings and provisional asset references remain limited. User control, actual applied parameters and acceptance of the same rendered revision must stay distinct; broader creative autonomy remains unverified.
