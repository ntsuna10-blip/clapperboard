# 已取代決策與歷史證據

| 欄位 | 內容 |
| --- | --- |
| 分類 | 已取代決策（retired / retired） |
| 狀態 | 逐項見本文證據標記；分類範圍：已取代的全域禁用決策與舊版宣稱；不是整個引擎或歷史成果退役 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

舊研究中的禁止條件、模型首選與驗收結果曾混在目前操作文件中。直接沿用會把過期政策變成新限制，或把狹窄的歷史成功當成當前完整能力。

## 原則

保留決策的適用版本、反例及取捨。最新有效決策優先；程式是否已同步是另一項證據。歷史證據不刪除，也不自動授予新版本採納或發布權。

## 試過與失敗

舊清冊曾把 ComfyUI 及本機 LLM 路徑整類列為退役，但公開樹仍有相關 adapter，後續版本亦恢復部分選配入口。這證明政策、清冊與執行路徑需要分別核對，不能宣稱它們已全面移除，也不能因存在程式就宣稱已就緒。

## 決策

**RETIRED｜整類引擎一律禁用的舊決策已被取代。** 目前工程方向保留 ComfyUI、Blender 及本機推論的選配支援，使用者決定第三方依賴。這不撤銷真正退役的作品、素材、批次或版本，也不自動恢復過去發布物。

**PARTIAL｜公開碼尚有歷史限制。** `capability_catalog`、部署可選性與個別 adapter 不完全相同；文件記錄差異，本次不修改核心、啟用功能或改變執行政策。

**RETIRED｜新建通用 Web 骨架的早期提案不適用現役核心。** 一份早期研究因未取得分享對話正文，以假設的專案定義提出 Next.js、FastAPI、Temporal、PostgreSQL 與物件儲存骨架。這是前提不足的替代方案，後續已明確採用現有原生前端、單一核心、SQLite 與既有路由。不能將該提案轉成新增框架、資料庫或排程服務的要求。

**RETIRED｜舊包型及模型首選不再是通用指引。** 早期內附 runtime 的可攜包流程保留為歷史；目前核心包安裝依其 manifest 與腳本。歷史模型排序、容量量測及 PASS 只在原條件成立，不能轉作所有硬體或新版本保證。

## 目前狀態

原文件完整備存，公開工作樹保留必要結論、現役證據與固定版本引用。無法取得完整原始收據的項目維持 **UNKNOWN**；沒有改寫 Git 歷史或移除歷史 Release。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

本文核對固定公開基準的清冊、路由及原文件，不將記錄存在稱為重新執行驗收。

- [`production/capability_catalog.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/capability_catalog.py)
- [`production/adaptive_deploy.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/adaptive_deploy.py)
- [`production/comfy_local_exec.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/comfy_local_exec.py)
- [`production/retired_film_versions.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/retired_film_versions.py)
- [`RELEASE-NOTES-2.2.0.md`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/RELEASE-NOTES-2.2.0.md)
- [`production/release.json`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/release.json)



## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Retired here describes superseded blanket policies, not every engine or historical artifact. Optional engine support is the current direction, while catalog and route differences remain documented. Historical tests and package instructions keep their original scope; this documentation change does not reactivate retired work or change production authorization.
