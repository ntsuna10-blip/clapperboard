# 局部修復：歷史驗收摘要與現行入口

本頁保留 `tests/test_local_repair.py` 的既有說明引用。原驗收紀錄日期為 **2026-11-30**；本次於 2026-12-02 依公開原始碼基準 `8ebd732b128f07b3b804e2ef8eb66c73199ebc8d` 整理。以下歷史 PASS 不代表本次已重跑引擎或完成新的成片驗收。

## 歷史結果與證據邊界

原紀錄在可丟棄的 run 副本中，令單一 CLIPS 產物失效，再執行局部修復。歷史收據記錄只重算受影響鏡頭及 CLIPS → ASSEMBLE → QC，下游重新驗證，上游語音、字幕與已驗收產物保持不變；另一情境記錄執行中斷後由既有租約與階段狀態續跑。原紀錄將這些情境列為 PASS，完整原始內容已另行保存。

仍未由這份歷史證據證明的範圍包括：真實 KEYFRAMES 產物的單鏡修復、多鏡同時失效、跨 run 修復、不同引擎／硬體下的回收與耗時，以及「修復後創作品質更好」。舊紀錄中的未使用引擎與零費用只描述該次執行範圍，不是全域引擎禁令或之後每次修復的費用保證。

## 現行入口與保護條件

[tools/new_work_production.py](../tools/new_work_production.py) 的 `repair_run()` 與 CLI `repair` 重用既有 auto job、artifact revision、租約、失效連鎖與寫入檢查。對一個已存在、有效且由自己管理的 run，先核對 artifact ID，再使用：

```powershell
python tools/new_work_production.py repair --run-dir ./runs/example --artifact CLIPS:shot-02
```

可用 `--expect-sha256` 釘住目前觀察到的受損內容雜湊。CLI 會寫入該 run 的修復產物與證據；本頁沒有執行這個命令。

原始碼保護條件包括：單一 job 的 run、產物 ID 存在、拒絕 locked／adopted 產物、拒絕仍有效的執行租約；中斷續跑不應再次 reject 同一修復，超出修復範圍的變動會以 `REPAIR_SCOPE_VIOLATION` 拒絕。KEYFRAMES／CLIPS 的 shot 級請求使用 `only_shots`，不據此宣稱所有階段都支援相同粒度。

來源：[auto_producer.py](../production/auto_producer.py) 的 `artifact_action()`、`_plugin_stage_request()`、`_plugin_capable()`、`run_job()`，以及上述 `repair_run()`。目前程式碼含有這些檢查，不等於本次重新驗證了所有中斷點。

## 可用測試與主題

```powershell
python -m pytest tests/test_local_repair.py -q
```

[現有測試](../tests/test_local_repair.py)包含拒絕有效或受保護產物、租約拒絕、單鏡及下游範圍、中斷續跑與上游變動拒絕。它使用注入的 executors 檢查協調契約；需另外保留真實引擎驗收證據。本次不附未取得的通過數。

- [品質、局部修復與可靠性證據](../docs/development-archive/entries/07-quality-and-reliability.md)
- [聲畫製作、時間與引擎交接](../docs/development-archive/entries/06-audiovisual-production.md)
- [確定性核心與執行邊界](../docs/development-archive/entries/01-deterministic-core.md)
- [已取代決策與歷史證據](../docs/development-archive/entries/09-superseded-decisions.md)
