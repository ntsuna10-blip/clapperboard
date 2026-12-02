# 插件作者驗收：歷史摘要與現行契約

本頁保留既有插件 README 的引用入口。原驗收紀錄日期為 **2026-11-30**；本次於 2026-12-02 依公開原始碼基準 `8ebd732b128f07b3b804e2ef8eb66c73199ebc8d` 整理。原記錄中的 PASS 與測試次數屬歷史結果，本次沒有重新安裝插件或執行引擎驗收。

## 保留的結論與限制

| 歷史驗收範圍 | 可保留的結論 | 不可擴張的推論 |
|---|---|---|
| 純資料風格包 | 宣告既有 capability 的資料資產可經 registry 進入 DirectorPlan／creative，並保存來源；明確故事 style 優先。 | 使用測試 adapter 的 A/B 不代表真實畫面品質改善；部分 adapter 當時未消費 creative。 |
| 模型設定型插件 | 相同 adapter 程式碼可搭配不同 manifest 身分與設定，驗證安裝、解析、回滾及來源記錄。 | 當時未完成真實 CPU／GPU TTS 的音訊效果比較，不能宣稱兩者品質等同或更好。 |
| 可選 output 契約 | manifest 宣告、adapter 回覆及生成 WAV 的可量測欄位有各自檢查入口。 | 技術欄位通過不等於語意正確、創作可採納，或所有媒體容器都已驗收。 |

現行作者介面以[插件 SDK](PLUGIN_SDK.md)為準。原始碼依據為 [plugin_registry](../production/plugin_registry.py)、[output_sanity](../production/output_sanity.py)、[capability_catalog](../production/capability_catalog.py) 與 [new_work_production](../tools/new_work_production.py)。本次文件整理沒有修改這些介面或修復未知的執行問題。

## 公開樹中存在的檢查入口

```powershell
python -m pytest tests/test_manifest_output_contract.py tests/test_plugin_resources.py tests/test_capability_discovery.py -q
```

這些檔案目前存在；需在具備 pytest 與相符相依的平台執行，結果另行保存。它們不能取代舊紀錄中未公開的完整驗收腳本，也不能用測試檔存在來宣稱本次已通過。

## 主題導覽

- [插件契約與執行環境](../docs/development-archive/entries/03-plugin-and-runtime.md)
- [導演意圖與創作採納](../docs/development-archive/entries/04-director-intelligence.md)
- [品質、局部修復與可靠性證據](../docs/development-archive/entries/07-quality-and-reliability.md)
- [已取代決策與歷史證據](../docs/development-archive/entries/09-superseded-decisions.md)
