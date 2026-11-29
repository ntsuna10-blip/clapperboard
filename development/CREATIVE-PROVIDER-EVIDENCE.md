# CREATIVE-PROVIDER-EVIDENCE｜生產故事改用既有授權 provider 介面（唯讀證據）

日期 2026-11-30（Asia/Taipei）。基線 worktree `<integrated-worktree>` @ `33613d3`（分支 `<internal-branch>`，清潔）。
程式與測試 commit：`faf4b05aa48f887010abb555f2d4fbbeec09cd4c`（4 files，+1089/−52）。本文件與 RESULT.md 的 docs/evidence commit 見 `git -C <worktree> log -1 --format=%H`。
Python `python`（3.14.10）。未改 app UI/payload、release toolchain、已發布 repo、正式資料、插件安裝；未建立或啟用任何 Windows 排程工作。

## 0. 結論

| 項目 | 結果 |
|---|---|
| 生產故事生成路徑 | `shot_assist.WritingAssistance`（既有 provider 介面；無新 provider client） |
| `story --generate-provider {openai,gemini}` | 已實作；與 `--spec`／`--generate` 互斥 |
| `tools/daily_production.py` | 已實作（quote 就緒檢查 → provider 故事 → formal new-work 產線 → daily receipt） |
| 聚焦測試 | **34 passed**（`tests/test_new_work_production.py` 23＋新增 `tests/test_creative_provider.py` 11） |
| 本機 dry-run（openai 故事＋每日 runner） | 兩者皆 **BLOCKED、exit 2、未產生故事或母帶** |
| 正式資料 `<data-dir>/receipts.sqlite3` | dry-run 前後 **SHA-256、bytes、mtime 完全相同**；無 WAL/journal 新檔 |
| 付費呼叫／金鑰重試／提高額度 | **0**；僅各一次本機 quote 檢查（未送 HTTP、未解密金鑰） |
| 排程工作 | 未建立、未啟用（既有 LS5 排程工作未觸碰） |

## 1. 變更範圍

- `tools/new_work_production.py`：新增 provider 故事來源（validator 接受 `source.kind=provider` 並要求真實 provenance）、`--generate-provider`、provider 設定唯讀隔離、`generate_story_via_provider`、`provider_story_readiness`、receipt／four-track 條件化。
- `tools/daily_production.py`（新）：每日自主產片「已備妥入口」；blocked → exit 2，READY → provider 故事＋formal pipeline＋receipt。
- `tests/test_creative_provider.py`（新，11 tests）＋ `tests/test_new_work_production.py`（新增 1 個 provider receipt pipeline test）。
- 本文件（worktree 副本：`development/CREATIVE-PROVIDER-EVIDENCE.md`）與 `RESULT.md`。

未新增 provider 套件／client／金鑰儲存；未改 `shot_assist.py`、`provider_settings.py`、Studio UI 或任何正式入口。

## 2. 整合設計（複用既有授權）

### 2.1 呼叫鏈

1. `isolate_provider_settings(source_db, run_dir)`：以 `mode=ro` 開啟 Studio 的 `receipts.sqlite3`，只複製 `provider_settings_v1`／`provider_preferences_v1`（含 DPAPI protected_key blob 原樣）到 `<run>/provider/provider-settings.sqlite3`。正式資料檔不被開啟成可寫，任何 operation／usage 收據只落在 run dir 的隔離 DB。
2. `generate_story_via_provider(provider, ...)`：
   - `shot_assist.WritingQuote(provider=..., target="story", text=<繁中嚴格 JSON 指示>)` → `WritingAssistance.quote()`（既有 max_cost／key 檢查）。
   - `WritingAssistance.submit(WritingInput(operation_id=uuid4, share_text=True, ...))`；沿用既有 DPAPI 解密、金鑰、預算與 `writing_assistance_v1` usage 收據。
   - 狀態處理：`READY`→submit；`DRAFT`→解析＋驗證；`BLOCKED`（含 `COST_LIMIT`／`*_DISABLED_OR_NO_KEY`／`KEY_UNREADABLE`）→fail closed；`FAILED`（401/400/402/403/404/429/INCOMPLETE 等）→fail closed；`CONFLICT`→fail closed；`UNKNOWN`→**僅 1 次有界重送**（清除 run 隔離 DB 中同 payload 的 UNKNOWN 佔位後，同一 operation id 重送；不無限輪詢）。
   - 每次失敗都在 `<run>/evidence/provider-generation.json` 留下 quote／submit 狀態與原因；不輸出任何故事。
3. `DRAFT` 成功：`_extract_json_object` 解析 → 注入 `schema/mode/source`（模型不能自稱 provenance）→ 既有 `validate_story_spec` 驗證 → staged `inputs/story_spec.json` 的 `source` 記錄：
   `kind=provider, provider, model, usage, estimated_cost_cents, response_id, request_id, operation_id, attempts, share_text=true, instruction_sha256, generated_at`。
4. `run_pipeline` receipt 的 `creative_source` 提升同一組欄位；`policy.creative_generation` 與 four-track `AUTONOMY` 依來源條件化（provider 來源時 `AUTONOMY.status=prepared`；`CREATIVE` 仍 blocked，只剩資產／音色缺口）。
5. `tools/daily_production.py`：`--provider`、`--run-root`、`--provider-db`、`--date`（Asia/Taipei）、`--shots`、`--plugins-from`。每日 run dir `<run-root>/<YYYY-MM-DD>-<provider>`；先一次 quote 就緒檢查（未 READY/DRAFT → 寫 blocked receipt、exit 2、訊息明示 nothing was produced），READY 才生成故事並跑 formal `run_pipeline`，最後寫 `daily-receipt.json`（`creative_source`、pipeline stages／receipt SHA／master、policy）。同日重跑已完成 run dir 直接回 `ALREADY_PRODUCED`，不重複生成。

### 2.2 指示文（繁中、strict JSON）

要求模型只輸出 `{"title","characters","settings","shots":[{"shot","beat","blocking"}...],"dialogue":[{"shot","speaker","text","text_en","text_zh_compact"}...]}`；2–3 鏡、每鏡最多 1 句對白、`text_zh_compact` ≤12 字、`text_en` 非空；繁中指示長度 646 字（2 鏡）／784 字（3 鏡），低於 `WritingQuote.text` 的 1800 字上限。每日 brief 由日期＋固定主題輪替決定（daemon 無需人工輸入；同日重跑因 payload digest 相同而重用既有 DRAFT，不重複計費）。

### 2.3 Fail-closed 原則

BLOCKED/FAILED/UNKNOWN（重試後仍未知）/CONFLICT/invalid JSON/schema 不符 → 非零 exit（story=2，daily blocked=2、pipeline 失敗=1），不產生 story spec 或母帶；**永不** fallback 到 `agent.external-cli`、不提高 `max_cost`、不重試失效金鑰、不假造故事或 provenance。

## 3. 測試證據

命令（frozen code）：

```
cd <integrated-worktree>
python -m pytest tests/test_new_work_production.py tests/test_creative_provider.py -q --basetemp <tmp-dir>\pytest-final
→ 34 passed in 17.40s
```

原始 log：`<internal-docs>\creative-provider-evidence\pytest-focused.log`

覆蓋（全部無網路、無真金鑰；以 `monkeypatch` 假 transport＋fixture key 經本機 DPAPI 保護）：

| 測試 | 驗證 |
|---|---|
| blocked 無 key 列 | `CREATIVE_BLOCKED`、reason `OPENAI_DISABLED_OR_NO_KEY`、transport 未被呼叫、無 story、source DB byte-identical |
| blocked `max_cost=0`（key 存在） | reason `COST_LIMIT`、quote 估算 1 分／上限 0、無 HTTP |
| failed 401 | `CREATIVE_PROVIDER_FAILED`、reason `KEY_REJECTED`、僅 1 次呼叫、無 story |
| UNKNOWN → 1 次有界重試成功 | transport 呼叫 2 次、**同一 operation id**、`source.attempts=2`、DRAFT 經 `stage_story` 成功 |
| UNKNOWN 兩次 | 重試上限 2 次呼叫後 `CREATIVE_PROVIDER_UNKNOWN`、無 story |
| valid JSON accepted | 解析＋既有 validator 通過；provider/model/usage/cost/response_id/request_id/operation_id 落 staged `source` |
| invalid JSON rejected | `CREATIVE_PROVIDER_INVALID_JSON`、無 story |
| JSON 但 schema 不符 | `CREATIVE_PROVIDER_INVALID_STORY`、無 story |
| 同日重複請求 | 既有 reusable DRAFT 路徑，第 2 次不再呼叫 provider |
| daily runner blocked（openai cap 0） | exit 2、`CREATIVE_BLOCKED`、`nothing_produced=true`、run dir 無 `inputs/story_spec.json`／pipeline `receipt.json`／`*.mp4`、source DB 未變 |
| daily runner gemini 無 provider 列 | exit 2、reason `GEMINI_DISABLED_OR_NO_KEY` |
| daily runner READY 接線 | provider 故事→formal pipeline→daily receipt（stages／SHA／creative_source=provider）；同日重跑 `ALREADY_PRODUCED` |
| provider receipt pipeline（fake plugins＋ffmpeg） | `run_pipeline` receipt `creative_source.kind=provider`、operation/usage/cost、`AUTONOMY=prepared`、`CREATIVE` 只剩資產缺口 |

既有 `tests/test_new_work_production.py` 全數維持綠燈（dev-cli 來源行為不變）。

## 4. 本機 dry-run（BLOCKED，如實）

### 4.1 機器現況（實測，read-only）

`<data-dir>/receipts.sqlite3`（86,286,336 B，schema_version 37）的 `provider_preferences_v1`：
`openai enabled=1 max_cost=0 has_key=1`、`voai enabled=1 max_cost=10 has_key=1`（禁用）、`comfy enabled=1 max_cost=500 has_key=1`（禁用）；**無 gemini 列**。環境無 API key 變數。
openai key 存在但先前稽核已回 **HTTP 401 invalid_api_key**（見 internal model-source audit §2 #2）；本次**未再驗證、未重試該金鑰**。

### 4.2 指令與結果（各僅一次本機 quote）

```
python tools/new_work_production.py story \
  --run-dir <local-workspace>\creative-provider-dryrun\story-openai --generate-provider openai
→ exit 2；error.code=CREATIVE_BLOCKED
  quote: {status: BLOCKED, reason: COST_LIMIT, estimated_cost_cents: 1, max_cost_cents: 0}
  message: 請在 Studio「服務設定」…填入有效 API Key，並把「每次上限」（max_cost）調高…

python tools/daily_production.py \
  --run-root <local-workspace>\creative-provider-dryrun\daily --date 2026-11-30
→ exit 2；status=CREATIVE_BLOCKED，reason=COST_LIMIT，nothing_produced=true
  message: …未產生故事或母帶（nothing was produced）…
```

兩者皆未送出任何 provider HTTP 請求、未解密金鑰（quote 在 `COST_LIMIT` 即止）、未提高 `max_cost`、未呼叫 `agent.external-cli`。

### 4.3 未產生 story/master 的核對

```
story-openai\evidence\provider-generation.json        （失敗證據）
story-openai\provider\provider-settings.sqlite3        （run 隔離設定副本）
daily\2026-11-30-openai\daily-receipt.json              （blocked receipt）
daily\2026-11-30-openai\evidence\provider-readiness.json
daily\2026-11-30-openai\provider\provider-settings.sqlite3
→ 無 inputs/story_spec.json、無 inputs/director_plan.json、無 pipeline receipt.json、無 *.mp4
```

### 4.4 正式資料零寫入核對

```
<data-dir>/receipts.sqlite3
pre : sha256=FE746332FB5D0572D0395E310ECAD592DF1998CAB51B5E585C33789A4C5C736F bytes=86286336
      last_write_utc=2026-11-29T15:17:24.7055535Z
post: sha256=FE746332FB5D0572D0395E310ECAD592DF1998CAB51B5E585C33789A4C5C736F bytes=86286336
      last_write_utc=2026-11-29T15:17:24.7055535Z
```

無新增 `-wal`／`-shm`／`-journal`。read-only 查詢仍為 `writing_assistance_v1` 1 列、provider 列不變。
排程工作：未建立、未啟用；既有「LS5 Managed Production」「LS5 Scheduled Production」等維持原狀未觸碰。

## 5. 解鎖步驟（唯一設定＝Studio provider 設定）

不需改程式、加環境變數或重啟第二層服務；本工具每次執行都從 Studio 的 provider 設定 DB 以 read-only 複製最新值。

1. 開 Studio（正式入口 `http://127.0.0.1:18646`）→「服務設定」。
2. OpenAI：保持/勾選啟用；把 API Key 換成**有效且已授權**的金鑰並保存；「每次上限（max_cost）」調到 **> 單次估算**（目前 2 鏡指示估算 1 分；建議先設 5–10 分＝USD 0.05–0.10，之後依實際需要調整）。儲存後 revision 會增加。
   - 目前卡點是 **max_cost=0**（`COST_LIMIT`），且既有 key 已 401；兩者都要處理才算解鎖。
3. Gemini（替代路徑）：啟用 Gemini、填有效 key、勾選付費專案確認、上限 > 估算（目前 2 分；建議 5–10 分）。
4. 驗證（仍可先不產片）：
   ```
   python tools/new_work_production.py story --run-dir <run> --generate-provider openai
   ```
   成功時 exit 0，`<run>/inputs/story_spec.json` 的 `source` 應為 `kind=provider` 並含 operation_id／usage／estimated_cost_cents。
5. 每日自主入口（尚未建立排程，需人工或另行授權後呼叫）：
   ```
   python tools/daily_production.py --run-root <daily-run-dir>
   ```
   READY 時產出 `<run-root>/<date>-<provider>/`（story spec、formal pipeline、receipt、master）；BLOCKED 時 exit 2 且不產生故事／母帶。

## 6. 殘餘與限制

- **既有介面輸出上限**：`shot_assist` 的 openai 路徑 `MAX_OUTPUT_TOKENS=400`（gemini 1024）。2 鏡精簡 JSON 可能逼近上限；若截斷會以 `INCOMPLETE_DRAFT`/JSON 無效 **fail closed**（不假造）。Gemini 對長輸出的餘裕較大。本次未修改共享介面常數（超出授權範圍）。
- **未實測付費成功路徑**：本機無有效 key／額度，blocked→READY 的真實 provider 回應（含 usage 計費）未驗；測試以假 transport 覆蓋狀態機。
- **four-track CREATIVE 仍 blocked**：文字來源解鎖後仍剩 npr/blender 內建 internal sample 樣板場景與 voice 單一音色缺口；`AUTONOMY` 為 prepared（本工具不建立排程）。
- 未改正式資料、未建立排程、未發布、未改 UI／release toolchain／插件安裝；未重啟 studio 18646。
- 每日 runner 的 plugins 來源預設仍為 `<data-dir>/plugins` 的唯讀複製；正式產線階段需要已安裝 plugins 與既有 GPU/voice 環境。

## 7. 證據檔案

- `<internal-docs>\creative-provider-evidence\`：
  `story-generate-provider-openai.log`、`story-generate-provider-openai.exit.txt`、
  `daily-production-blocked.log`、`daily-production-blocked.exit.txt`、
  `pytest-focused.log`、`formal-db-pre.txt`、`formal-db-post.txt`、`formal-provider-rows-post.json`、`dryrun-files.txt`
- dry-run run dirs：`<local-workspace>\creative-provider-dryrun\`
- 程式與測試：commit `faf4b05`
