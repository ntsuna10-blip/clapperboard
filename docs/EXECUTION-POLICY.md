# 製作與發布執行政策

公開版由 [production/execution_phase.py](../production/execution_phase.py) 讀取資料目錄的 `execution-policy.json`。私人工作單不隨公開版分發；缺少政策時正式製作與發布維持阻擋。這是准入契約，不是完成驗收的替代品。

## 實際判斷順序

| 條件 | 結果 |
| --- | --- |
| 政策不存在、不可解析或不是物件 | `EXECUTION_POLICY_UNAVAILABLE` |
| 作品或批次命中退役清單 | `WORK_PERMANENTLY_RETIRED` |
| 既有資料庫保存人工暫停 | `MANUALLY_PAUSED` |
| 暫停狀態無法可靠讀取 | `EXECUTION_POLICY_UNAVAILABLE` |
| 工作優先權或對應 scope 設為開發暫停 | `PAUSED_DURING_DEVELOPMENT` |
| 必要驗收門檻缺少有效格式的紀錄 | `FORMAL_ACCEPTANCE_UNVERIFIED`，並列缺項 |
| 缺少明確 `allow_production=true` | `FORMAL_ACCEPTANCE_UNVERIFIED` |
| publishing scope 缺少 `allow_publishing=true` | `FORMAL_ACCEPTANCE_UNVERIFIED` |
| 以上條件皆滿足 | 函式回傳 `None`；命令列顯示 `ALLOWED` |

製作需要 `integration`、`defects`、`technical`；發布另外需要 `publishing`。每筆 gate 必須是物件，具有 `status: "PASSED"` 與非空 `evidence` 字串。單純 `"integration": "PASSED"` 不符合現役解析方式。

## 未驗收時的範例

下列只示範結構，保持未授權、未通過，不可直接作為放行證據：

```json
{
  "schema": "clapperboard-execution-policy/1",
  "retired": {"batch_id": null, "work_ids": []},
  "allow_production": false,
  "allow_publishing": false,
  "gates": {
    "integration": {"status": "UNKNOWN", "evidence": ""},
    "defects": {"status": "UNKNOWN", "evidence": ""},
    "technical": {"status": "UNKNOWN", "evidence": ""},
    "publishing": {"status": "UNKNOWN", "evidence": ""}
  }
}
```

實際驗收完成後，依操作者授權更新對應紀錄。不能填入範例 PASS、刪除暫停或退役紀錄來繞過缺少的證據。現行 parser 檢查 gate 格式及非空證據字串，沒有獨立驗證該證據內容；藝術品質、產物身分及發布授權仍由相關正式流程核對。

## 唯讀查詢

```text
python -m production.execution_phase --data-dir <DATA_DIR> --scope production
python -m production.execution_phase --data-dir <DATA_DIR> --scope publishing
```

`DATA_DIR` 應為目前安裝實際使用的資料目錄。查詢結果只對指定 scope 與當時狀態有效，不會啟動工作或取得新的授權。
