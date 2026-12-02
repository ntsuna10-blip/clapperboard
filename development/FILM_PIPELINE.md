# 影片管線與執行邊界

公開原始碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`（2026-11-30）。文件整理：2026-12-02。本頁說明現有入口與使用限制；歷史驗收結果另見[開發決策索引](../docs/development-archive/README.md)，不代表已在讀者的環境重新驗收。

## 管線與產物

製片任務由 [production/auto_producer.py](../production/auto_producer.py) 的同一套階段機執行。開發用入口 [tools/new_work_production.py](../tools/new_work_production.py) 準備故事、導演意圖、時間線與插件設定，再交給既有階段機。

| 階段 | 用途與邊界 |
|---|---|
| 故事與分鏡準備 | 驗證故事 spec，保存導演意圖與輸入來源；明確的使用者／故事設定優先於資料包預設。 |
| AUDIO_PREP／SUBTITLES | 產生或接收語音，依實際媒體建立對白窗口與字幕；語音輸出契約與品質 gate 各自記錄結果。 |
| KEYFRAMES／CLIPS | 依能力目錄、已安裝插件與設定派送。這份公開基準的 new-work 必要路徑對應 `npr.illustration` 與 `blender.npr-scene`；它們不是所有影片生成需求的通用替代品。 |
| ASSEMBLE | 使用 FFmpeg 合成已通過前段檢查的產物，保留來源、交付收據與色彩標記。 |
| QC | 依 `ls5-delivery-verdict/1` 記錄可量測的交付判定；技術檢查通過不等於創作效果已被人工採納。 |
| 交付與發布 | 保存交付結果；對外發布仍須符合操作者設定的[執行政策](../docs/EXECUTION-POLICY.md)。 |

能力與插件身分的來源為 [production/capability_catalog.py](../production/capability_catalog.py) 的 `STAGE_CAPABILITIES`；實際執行還須通過安裝狀態、相容性與資源準入。new-work 的必要插件路徑在無法滿足條件時拒絕執行，不會把缺少的插件假裝成成功產物。

## 使用既有入口

先依[專案安裝說明](../README.md)配置 Python 相依套件，提供合法的故事檔與已安裝插件。以下以儲存庫根目錄中的 `story.json`、`data/plugins` 與獨立的 `runs/example` 為例；請換成自己的有效輸入：

```powershell
python tools/new_work_production.py story --run-dir ./runs/example --spec ./story.json --plugins-from ./data/plugins
python tools/new_work_production.py run --run-dir ./runs/example --plugins-from ./data/plugins
```

`story` 準備輸入，`run` 會執行已設定的生成與合成工作。此入口用 `RunScope` 把輸出限制在指定 run 目錄，並從已安裝 registry 複製執行所需狀態；不是替讀者自動安裝外部引擎、下載權重或補齊私人故事資產。CLI 選項與支援的 story schema 以同檔 `main()`、`stage_story()`、`run_pipeline()` 為準。

需要修復既有 run 的產物時，參考[局部修復入口](RESULT-local-repair.md)；插件作者參考[SDK](PLUGIN_SDK.md)。

## 能力目錄引用與歷史邊界

此路徑同時被能力目錄的 `source_ref` 引用。該欄位只是來源說明，不能據此判定某個模型已安裝、已啟用、屬正式能力，或已通過目前硬體的驗收。請分別查目前的能力狀態、插件 manifest、執行政策與資源檢查。

舊紀錄中「該次未使用 ComfyUI／llama.cpp」只描述那次測試範圍；是否可用必須依具體 capability／plugin ID 與當前設定判定。原始碼對特定舊 ID 的退役限制仍存在，本文件沒有變更它們，也不把一次測試的限制擴張成所有外部引擎的全域禁令。

私人故事正典、鎖定對白、正式素材、模型權重與外部服務憑證不隨本 repository 提供。外部引擎、素材與模型的授權及費用條件仍由各自來源決定。缺少的私人輸入或引擎驗收，不能用歷史 PASS 補成目前的成功結論。

## 主題與現有證據

- [確定性核心與執行邊界](../docs/development-archive/entries/01-deterministic-core.md)
- [聲畫製作、時間與引擎交接](../docs/development-archive/entries/06-audiovisual-production.md)
- [品質、局部修復與可靠性證據](../docs/development-archive/entries/07-quality-and-reliability.md)
- [已取代決策與歷史證據](../docs/development-archive/entries/09-superseded-decisions.md)
- [階段插件契約測試](../tests/test_stage_plugin_contract.py)、[局部修復測試](../tests/test_local_repair.py)：提供目前程式的可檢查契約，測試存在不等於本次已執行通過。
