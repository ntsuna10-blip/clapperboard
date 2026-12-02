# 插件契約與執行環境

| 欄位 | 內容 |
| --- | --- |
| 分類 | 已採用（adopted / current） |
| 狀態 | 逐項見本文證據標記；分類範圍：既有安裝、宿主與派送契約 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

插件出現在清冊、已下載或 adapter 返回成功，都不足以證明它能完成這次作品所需的工作。安裝、相容、資源准入、執行、效果與採納各有證據範圍。可用性應由現役契約及實際執行路徑決定。

## 原則

共用現有插件登錄、設定 Schema、能力清冊、資源庫、部署計畫與效果帳本。使用者保留第三方工具與模型選擇權；支援某引擎不等於每個安裝都應自動下載或啟用它。

## 試過與失敗

安裝封包校驗成功仍可能缺少模型或正確輸出種類；子程序隔離也不是作業系統安全沙箱。曾有內容包以替身 adapter 完成接線，輸出卻沒有內容差異；相反地，位元改變也不證明藝術品質變好。這些反例限制宣稱範圍，不應用來否定已成立的安裝或契約檢查。

## 決策

**IMPLEMENTED｜安裝交易與相容性解析可以復用。** 登錄器已有 staged install、鎖、驗證、替換、回滾，以及相容性、相依項與部署計畫。共用資源盤點及資源准入亦已有程式。這些應接到使用者原有入口，而非建立第二套插件管理器。

**PARTIAL｜還原結果仍需重讀。** 更新失敗後，重讀版本、設定與啟用狀態，分清已還原與還原待確認；固定的恢復訊息不代替結果核對。程式目錄回退也不保證相依項或資料遷移一併回退。本次沒有操作現役安裝。

資料型內容包由內容 resolver 消費，可執行能力 resolver 則選 adapter。資料包不能直接執行，不應因此被誤判為未安裝；payload、安裝 bootstrap、API 可見與實際調用亦各有範圍。

**IMPLEMENTED｜宿主有程序與輸出限制。** 插件宿主以獨立程序交換 JSON，限制環境、輸出量與逾時；派送將失敗分類後決定重試或回退。這降低失控範圍，但不能宣稱可安全執行任意惡意插件。實際檔案、網路與權限邊界仍由執行環境及契約負責。

**PARTIAL｜設定與結果需追到宿主。** 白名單之外的引擎位置環境覆寫不一定傳入；引擎與 FFmpeg 必須在實際宿主可見範圍可用。`/api/plugins/run` 的 HTTP 200 仍須核對 `result.ok`、錯誤及輸出。NPR 1.2.0 的幀率及鏡頭數取自 request，不能因設定已儲存就推定已被消費。[1]

**PARTIAL｜未知副作用要先對帳。** 證明未送達的失敗才適合直接重試；已送達、回應遺失或逾時可能已有結果。現有核心回退路徑也須確認是否會產生重複外部副作用，不能僅由「不重試原插件」推論整條鏈安全。純計算且已隔離的回退不必因此停用。

**PARTIAL｜能力與效果須綁定本次條件。** Manifest 的 capability、輸入輸出種類、模型／引擎版本、設定與資源證據應和實際 consumer 對得上。只用插件識別碼連接歷史效果，不能證明新版本同樣有效。計畫中的 model selection、已寫入的 applied 標記與真正執行的 payload 要各自核對；未啟用功能不能寫成預設能力。

**RESEARCH｜最小整併在既有契約。** 前後端共用有效型別、數值範圍、必要依賴與鎖定權限；空白數值不能直接當零。資源已存在但未通過可讀性或准入檢查時，清楚呈現缺口。部署前的必要下載、來源、空間、用途與費用仍須符合操作者選擇。

**RESEARCH｜以實際發行變體決定採用。** 根目錄授權不一定涵蓋預設 binary 的全部元件；Python 版本宣告不保證指定 Windows ABI 有 wheel；停用遙測也不能單獨證明沒有外連。已有 Ruff、pytest、Playwright、AST 路由檢查與發行清冊時，先確認缺口與適用輸入，再評估候選工具。研究清單不轉成整批安裝、全域 hook 或另一套工具平台；現役是否安裝仍需本機證據。

分析工具也可能執行專案設定、載入插件或解析外部參照，須按實際輸入限制執行及網路範圍。零命中或清冊完整，不能單獨證明交付實物、素材權利與授權均已核對。

**RESEARCH｜就緒與成本對應實際配置。** 固定模型、adapter、編碼器、套件修訂、精度與取樣設定，核對實際後端；API 名稱存在不代表安裝版支援。載入、生成、解碼的資源峰值，以及冷啟動、暖機、傳輸與重編成本分別量測。切換 adapter、融合或量化前保留可恢復基準，核對停用後的殘留。相同 seed 只固定部分隨機來源，不承諾跨環境逐位元相同。

## 目前狀態

**UNKNOWN**：公開原始碼、模型檔名或硬體快照不能證明使用者機器已完成安裝，亦不能保證目前任務可執行。ComfyUI、Blender 與本機推論保留選配支援方向；部分公開舊清冊與現行決策仍有差異，詳見歷史決策條目。本次僅整理文件，不修改 registry 或放寬安裝權限。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

外部程式、模型與衍生權重、卡片資料及素材分別記錄來源、版本與許可；程式碼的 MIT 標記不能代表其餘內容。未取得完整內容及許可的卡庫不列為已交付能力，非商業、研究限定或條件未明的內容也不能直接改標專案 GPL 納入公開包。原作者通知須保留；格式規格不授權所有解析器。本文保留來源對帳原則，未重新裁定各上游現行條款。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

公開測試包含安裝交易、相依解析、插件宿主上限與派送分類。本文保留實作與測試位置，不引用歷史通過總數作為目前端到端成功證據。

- [`production/plugin_registry.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_registry.py)
- [`production/plugin_deps.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_deps.py)
- [`production/plugin_host.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_host.py)
- [`production/plugin_dispatch.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_dispatch.py)
- [`production/plugin_resources.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_resources.py)
- [`production/plugin_effects.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/plugin_effects.py)
- [`production/capability_catalog.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/capability_catalog.py)
- [`tests/test_plugin_install_tx.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_plugin_install_tx.py)
- [`tests/test_plugin_host_caps.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_plugin_host_caps.py)
- [`tests/test_plugin_dispatch.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_plugin_dispatch.py)

- [Python 子程序規格](https://docs.python.org/3/library/subprocess.html)
- [HTTP 狀態語意](https://www.rfc-editor.org/rfc/rfc9110.html)

1. [歷史宿主、設定與輸出範圍](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/development/BUNDLED-PLUGIN-ACCEPTANCE.md)。

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Reuse the existing registry, transactional installer, dependency planner, plugin host and effect records. Installation, readiness, execution and creative improvement need separate evidence. Process isolation is not a security sandbox, and fallback after an uncertain external effect requires reconciliation. Optional engines remain a user choice.
