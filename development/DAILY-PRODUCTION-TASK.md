# LS5 每日自主產片 Windows 排程（已備妥，未建立、未啟用）

日期 2026-11-30（Asia/Taipei）。隔離 worktree `<integrated-worktree>`
（分支 `<internal-branch>`，基線 `6817cac`）。本文件描述已備妥的每日本機產片路徑。
**本次未建立、未啟用任何 Windows 排程工作；工具也不會自動建立。**

## 0. 現況

| 項目 | 狀態 |
|---|---|
| `tools/Daily-Production.cmd` | 已備妥；預設參數本機實跑 exit 2（`CREATIVE_BLOCKED`／`COST_LIMIT`），未產生故事或母帶 |
| `tools/Register-DailyProductionTask.ps1` | 已備妥；預設 dry run 只印計畫，明示 `-Enable` 才註冊 |
| Windows 工作 `LS5 Daily Production` | **未建立**（`Get-ScheduledTask` 查無；既有 LS5 工作未觸碰） |
| CREATIVE provider | 仍 blocked：openai `max_cost=0`（`COST_LIMIT`）、無 gemini 列；未解密金鑰、未送 HTTP、未付費 |

程式與測試 commit 為 `ade5d14`（3 files，+246）；測試與本文件、`RESULT.md` 以 docs commit 提交，
最終 SHA 見 `git -C <worktree> log -1 --format=%H`。

## 1. wrapper：`tools/Daily-Production.cmd`

ASCII only、CRLF，慣例與 `tools/Scheduled-Production.cmd` 相同：

- `cd /d "%~dp0.."` 切到 repo 根；python 解析：`%LS5_PYTHON%` → `python` → `python`。
- 固定執行：`"%PYTHON%" -X utf8 -B tools\daily_production.py --run-root <daily-run-dir>`。
- 小型 log：`<local-workspace>\logs\daily-production.log`（UTF-8、逐次 append start／JSON 輸出／exit code）。
- 退出碼原樣傳遞：`0` 完成或同日已產（`ALREADY_PRODUCED`）；`1` 產線失敗；`2` CREATIVE blocked（不產生故事／母帶）。
- 測試／驗證用環境變數覆寫（Task Scheduler 不使用）：`LS5_PYTHON`、`LS5_DAILY_RUN_ROOT`、
  `LS5_DAILY_PROVIDER_DB`、`LS5_DAILY_LOG`。

本機預設參數實跑（2026-11-30，唯讀正式 provider 設定）：

```
<integrated-worktree>\tools\Daily-Production.cmd
→ exit 2
→ status=CREATIVE_BLOCKED、reason=COST_LIMIT（估算 1 分／上限 0 分）、nothing_produced=true
→ run dir 僅 daily-receipt.json、evidence/provider-readiness.json、provider/provider-settings.sqlite3
→ 無 inputs/story_spec.json、無 pipeline receipt.json、無 *.mp4
```

正式資料 `<data-dir>/receipts.sqlite3` 前後 SHA-256／bytes／mtime 完全相同（read-only 隔離），無 WAL／journal 新檔。

## 2. 註冊腳本：`tools/Register-DailyProductionTask.ps1`

工作契約：名稱固定 `LS5 Daily Production`；目前互動使用者（`Interactive`、`Limited`）；每日 09:30（本機時間）；
動作是上面的 wrapper；`MultipleInstances=IgnoreNew`；工作目錄為 repo 根。

- 預設（不加 `-Enable`）：**dry run**，只印 JSON 計畫與 `Dry run only`，不做任何變更。
- `-Enable -WhatIf`：印出 enable 計畫，PowerShell `ShouldProcess` 攔下，不建立／不啟用。
- `-Enable`：需系統管理員 PowerShell；工作已存在時以同一名稱更新（`-Force`），不會建立第二個名稱。
- 腳本只有一個固定工作名稱、唯一一個 `Register-ScheduledTask` 呼叫，沒有 `Enable-ScheduledTask`／
  `Start-ScheduledTask`／`Unregister-ScheduledTask`，因此不會在未明示 `-Enable` 時建立或啟用任何工作。

### 啟用（唯一授權動作；本 session 未執行）

```powershell
# 1) dry run（不需管理員；只印計畫）
powershell -NoProfile -ExecutionPolicy Bypass -File <integrated-worktree>\tools\Register-DailyProductionTask.ps1

# 2) 明示 -Enable 才建立（系統管理員 PowerShell）
powershell -NoProfile -ExecutionPolicy Bypass -File <integrated-worktree>\tools\Register-DailyProductionTask.ps1 -Enable

# 3) 只想核對 -Enable 計畫而不變更
powershell -NoProfile -ExecutionPolicy Bypass -File <integrated-worktree>\tools\Register-DailyProductionTask.ps1 -Enable -WhatIf
```

腳本由自己的 `$PSScriptRoot` 解析 repo 根；若日後改由其他 checkout 使用，把上面路徑換成該 checkout 的
`tools\Register-DailyProductionTask.ps1` 即可。

### 停用／卸載（系統管理員 PowerShell）

```powershell
Disable-ScheduledTask -TaskName 'LS5 Daily Production' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'LS5 Daily Production' -Confirm:$false
# 核對：應查無此工作
Get-ScheduledTask -TaskName 'LS5 Daily Production' -ErrorAction SilentlyContinue
```

## 3. CREATIVE 解鎖後會發生什麼

唯一設定＝Studio 服務設定（見 `development/CREATIVE-PROVIDER-EVIDENCE.md` §5）：換有效且已授權的 key，
把 max_cost 調到高於單次估算（目前 2 鏡估算 1 分；建議先 5–10 分）。程式、環境變數、排程定義都不需改。

排程已啟用時，下一次 09:30：

1. wrapper 以同樣參數呼叫 `tools/daily_production.py`；先讀 Studio provider 設定（`mode=ro`）與一次 quote。
2. `READY`／`DRAFT` 才生成故事（既有 `shot_assist.WritingAssistance`；UNKNOWN 最多一次有界重送），再跑正式
   `new_work_production` 產線，全部寫在 `<daily-run-dir>\<YYYY-MM-DD>-openai\`。
3. 成功：daily receipt `status=COMPLETED`、`nothing_produced=false`、含 creative_source（provider/model/
   operation_id/usage/estimated_cost_cents）與 pipeline stages／receipt SHA／master；wrapper exit 0、log 記 `exit=0`。
4. 同日重跑：回 `ALREADY_PRODUCED`，不重複生成、不重複計費。
5. 仍 blocked（例如 key 失效、額度不足）：維持 exit 2、`nothing_produced=true`，log／receipt 記錄原因；不提高
   max_cost、不重試失效金鑰、不改用 `agent.external-cli`、不假造故事。

驗證（解鎖後、啟用排程前可先手動跑）：
```
python tools\new_work_production.py story --run-dir <run> --generate-provider openai
```

## 4. 安全邊界

- 排程只執行本機 wrapper；wrapper 只讀 repo 內程式與 `<data-dir>/receipts.sqlite3`（每日 runner 既有行為：
  `mode=ro`，只把 `provider_settings_v1`／`provider_preferences_v1` 複製成 run dir 內的隔離 DB）。
- provider 設定副本（含既有 DPAPI protected_key blob，同一 Windows 使用者才能解）留在 run dir；不複製到其他
  位置、不外傳。所有寫入都在 `<daily-run-dir>\` 與 log；不寫正式 `<data-dir>`。
- blocked 時不送 HTTP、不解密金鑰、不提高 max_cost、不付費、不產生故事／母帶。
- 工作名稱固定；未明示 `-Enable` 不建立；重複 `-Enable` 只更新同一個工作；不動既有
  `LS5 Managed Production`／`LS5 Scheduled Production` 等工作。

## 5. 測試

```
python -m pytest tests\test_daily_production_task.py -q
→ 5 passed（wrapper blocked：temp Studio DB＋temp run root、exit 2、receipt CREATIVE_BLOCKED、
  no story/master、source DB byte-identical；註冊預設 dry run 與 -Enable -WhatIf 皆不建立工作）

python -m pytest tests\test_daily_production_task.py tests\test_creative_provider.py -q
→ 16 passed
```

測試為 hermetic：不讀寫 `<data-dir>`、無網路、無真金鑰、不建立／變更任何 Windows 排程工作。
ruff（`E4,E7,E9,F`）乾淨。

## 6. 殘餘

- CREATIVE 仍 blocked（openai `max_cost=0`；既有 key 先前 401；無 gemini 列），所以排程即使啟用，目前每天也只會
  exit 2、不產片。這是刻意的 fail-closed，不是故障。
- 排程**尚未建立、未啟用**；需使用者明示授權後依第 2 節 `-Enable` 執行。
- 未實測解鎖後的真實 provider 付費回應／usage 計費（本機無有效額度）；狀態機由既有測試覆蓋。
- 未設 `StartWhenAvailable`：機器休眠／關機錯過 09:30 不會補跑；同日手動重跑安全（`ALREADY_PRODUCED`）。
- 正式資料根 `<data-dir>` 未寫入；未建立排程、未發布、未改 UI／release toolchain。
