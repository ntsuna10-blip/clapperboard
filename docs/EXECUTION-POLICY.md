# 執行政策（發行版）/ Execution policy (release build)

公開發行版不含維護者本機的內部工作單登錄與退役作登錄。為了不讓「沒有政策」被誤解成「允許」，production/execution_phase.py 在發行版採預設阻擋：

- 沒有資料目錄下的 execution-policy.json → 正式製作與發布一律 BLOCKED（EXECUTION_POLICY_UNAVAILABLE）。
- 依賴 receipts.sqlite3 的 durable pause 仍會生效（MANUALLY_PAUSED）。
- 要放行，操作者必須自備政策檔並明示 allow_production=true。

政策檔位置：安裝後的資料目錄，例如 C:\Clapperboard\data\execution-policy.json。最小可用範例：

    {
      "schema": "clapperboard-execution-policy/1",
      "retired": {"batch_id": null, "work_ids": []},
      "priority": "LOCAL_OPERATOR",
      "production": "ENABLED",
      "publishing": "DISABLED",
      "allow_production": true
    }

| 政策內容 | 結果 |
|---|---|
| 檔案不存在／不是物件 | BLOCKED / EXECUTION_POLICY_UNAVAILABLE |
| work_id 命中 retired.work_ids，或 batch_id 等於 retired.batch_id | BLOCKED / WORK_PERMANENTLY_RETIRED |
| 資料庫有 durable pause | BLOCKED / MANUALLY_PAUSED |
| priority=SOFTWARE_DEVELOPMENT_ONLY 或 production／publishing 為 PAUSED_DURING_DEVELOPMENT | BLOCKED / PAUSED_DURING_DEVELOPMENT |
| 沒有 allow_production=true | BLOCKED / FORMAL_ACCEPTANCE_UNVERIFIED |
| 以上皆非且已明示放行 | ALLOWED / POLICY_ALLOWED |

這是發行版專用的替代實作；未包含內部工作單登錄。是否把「本機政策檔」正式採入產品由維護者裁決。
