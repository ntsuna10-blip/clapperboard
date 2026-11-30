# OPERATIONAL-RECONCILIATION｜G4／G10／G11／G12 營運對帳（LS5/拍板）

- 日期：2026-11-30（Asia/Taipei）
- 工作根：`<integrated-worktree>`，分支 `<internal-branch>`
- 工作開始基線：`df6cb65`（clean，僅 untracked `.pytest-tmp/`）；對帳期間並行工作者已提交 `140a440`（A–E 矩陣 v2），本文件在其上追加，不重寫其判定。
- 性質：**營運／資料完整性對帳＋最小證據修正**。未發布、未改 accepted masters、未寫正式 `<internal-root>/data`、未新增 DB／排程／state store、未清除任何租約。host ledger（機器級）只以 `mode=ro` 讀取。
- 證據標籤：**fresh**＝本輪實際執行或唯讀查詢；**reused**＝引用既有收據／報告／本機會話紀錄。長 sha256 以縮寫表示者，完整值見 §7。

## 0. 結論

| 缺口 | 判定 | 一句話 |
|---|---|---|
| **G12** UNKNOWN GPU 操作 | **對帳完成；非正式資料遺失、非未知失敗** | 記錄只在機器級 host ledger；op 是已 `COMPLETED` 的 2026-11-24 本機 vision review GPU lease，live receipt 隨本機測試 worktree 刪除，但原始 receipt store 的封存副本在 `<archive>`（可讀、含 op/parent/terminal）。正式 receipts DB 0 命中，不重送。 |
| **G11** Managed Production LastResult=1 | **根因查明；非啟動失敗、非產品缺陷** | Studio 09:44:28 由任務成功啟動並服務到 11:03；11:03:42 被並行驗收工作者 `taskkill /PID 7792 /T /F` 誤殺（對方以為是自己測試殘留）；wrapper `exit $LASTEXITCODE` 把被殺子程序的 exit 1 當成任務結果。已補啟動／結束 evidence log。 |
| **G4** 正式 telemetry 寫入 | **預期行為，已揭露；文件宣稱已修正** | 寫入者是 `production/plugin_dispatch.py` → `production/plugin_registry.record_outcome`／`_save_state`，每次 plugin 呼叫寫 `last_outcome`、revision+1；排程鏈的 QC ASR 即一次。屬 P3 刻意 additive 證據面，但先前收據／文件未揭露；「正式資料零寫入」只在 `--data-dir` 指向唯讀複本時成立。 |
| **G10** 兩套 producer path | **保留兩套；只建議 bounded 整併** | 真正是 `production/auto_producer.py`（Studio queue／lease／resume；`tools/new_work_production.py` 是它的 orchestration client）與 `tools/scheduled_production.py`（Task Scheduler、不可變已核准來源）。共用底層 delivery／QC primitive；重複集中在 lock／resume／receipt／QC 編排，不是重複業務邏輯。本輪不做大型重構。 |

**邊界與殘留**：沒有動正式資料、沒有發布或重啟正式服務；G11 的「任務無健康監看／無自動重啟」與 G4 的「run 收據未列正式寫入」仍是營運殘留（見 §6）。

---

## 1. 方法與證據等級

- `python -m development.codex_brief --data-dir <internal-root>/data`（fresh，唯讀）：重現 host ledger 狀態與 UNKNOWN 原因。
- 正式 `<internal-root>/data/receipts.sqlite3`（86,286,336 B，sha256 `fe746332fb5d0572…`）：以 `mode=ro` 逐表查 op／parent，60 張表 0 命中。
- 機器級 host ledger `%LOCALAPPDATA%/LS5/host-admission.sqlite3`（40,960 B，sha256 `ffddc4734a1991a0…`）：`mode=ro` 讀 `host_active`／`host_control`／prompt 表；未寫入。
- 並行工作者 harness session 紀錄（本機 `<user-profile>/<harness>/sessions/--D-LS5--/<session-id>/session.v4.jsonl.zstd`，以 Node `zlib.zstdDecompressSync` 唯讀解壓搜尋工具輸出）：用於 G11 的 process／taskkill 證據。
- 受控重現（fresh）：以修改後 `Start-HostAdmission.ps1` 的暫存副本（stub child）驗證 start／exit log 與「子程序被 taskkill → wrapper exit 1」，跑完刪除；未啟動正式 Studio、未寫正式資料。
- 所有正式資料庫只以 `mode=ro` 開啟；本輪唯一正式資料相關副作用是「讀取」。

---

## 2. G12｜UNKNOWN GPU 操作 `5367504f-3683-4897-847e-208294a70a7a`

### 2.1 精確記錄與來源

- 記錄位置：**機器級** host ledger `%LOCALAPPDATA%/LS5/host-admission.sqlite3` 的 `host_active`（slot 1），不是正式資料：
  - `receipt_uri=file:///<local-workspace>/a former voice-QC package/a former test work-ep02-continuous-qc-20261124/data/receipts.sqlite3`
  - `operation_id=provider_job_id=5367504f-3683-4897-847e-208294a70a7a`、`parent_id=ce5134a6-a39c-4dea-9221-e86c3beadfce`、`kind=gpu`
  - 原記錄的 NTFS 檔案身分：device `8404997821300523610`、inode `1688849860580905`
  - `host_control.paused=1`；`host_prompt_attempt`／`host_prompt_origin`／`host_drained_prompt` 對這個 op 皆 0 筆（沒有綁定 managed prompt）。
- `development.codex_brief`（fresh）輸出：`host_admission.enabled=false、paused=true`，active `kind=gpu、state=UNKNOWN、reason=ORIGINAL_RECEIPT_UNREADABLE`。
- 原因碼語義：`host_admission.status_from()` 以 `mode=ro` 開啟 `receipt_uri` 失敗（檔案／資料夾不存在）時落入 `except (OSError, sqlite3.Error)`，回報 `ORIGINAL_RECEIPT_UNREADABLE`。**它是「登記的 receipt store 已不存在／不可讀」，不是 SQLite 內容毀損，也不是正式資料遺失。**
- live 路徑現況：`<local-workspace>/a former voice-QC package` 與其子目錄、`data/receipts.sqlite3` 皆不存在（fresh 確認）；整個本機測試 worktree 已被刪除。

### 2.2 這個操作是什麼、結果是什麼

- 原始 receipt store 的**封存副本**存在（fresh，唯讀）：
  `<internal-root><archive>/<archive>/07_Test_Artifacts/a former voice-QC package/a former test work-ep02-continuous-qc-20261124/data/receipts.sqlite3`
  - size 90,112 B、sha256 `f11270d94026ba6b46c38377c45e723115196292324e04b983573f2eb1274ab8`、mtime 2026-11-24 19:51:03 +08:00
  - `gpu_operations_v1`：op `5367504f-…` → `is_active=0、outcome=COMPLETED`（deadline 2026-11-24 20:48:38 +08:00）；同 store 另有 3 筆同類 lease，全部 `COMPLETED`
  - `gpu_reservation_parents_v1`：op → parent `ce5134a6-…`；`local_review_leases_v1`：此 op 在列
  - 封存目錄另含 `data/logs/ce5134a6-….log`（parent 的 llama.cpp log：`Qwen3.8-27B-Q4_K_M` + vision mmproj 本機 server；`qwen-vision` 類比）、`decision.json`、`qwen.json`／`gemma.json`、`speech/dual.json`／cue WAV／SRT 等判讀證據。
- 生產者（fresh，程式碼）：`gpu_guard.GPUResourceGuard.admit_local_review()` → `attach_decoder_job("Global\\LS4Review-" + operation)`、`reserve()`（寫 `gpu_operations_v1`／`gpu_reservation_parents_v1`／`local_review_leases_v1`）＋ `HostAdmission.claim(kind="gpu"|"cpu")`。因此 host ledger 的 `kind=gpu` 是 generic GPU lease，實際是**本機 vision review 的 GPU lease**（llama.cpp Qwen-VL），不是 ComfyUI provider job。
- 判讀結果（封存副本內）：`decision.json` status `WINDOWS_VERIFIED`、`speech/dual.json` status `FAIL`（cue-15690 PASS；cue-18380 whisper／sensevoice 文字不符）——這是**當時 QC 的判定結果**，不是資料遺失，也不改變 GPU lease 已 COMPLETED。
- 既有稽核（reused，`development/internal task register` P1 `host_blocker`）：先前只查 formal backups（2026-11-18 早於 job）、`p0-studio` backup、`voice-cutover` backup、資源回收筒、VSS（`D_VOLUME_NO_SHADOW_COPIES`）、Windows event 4688／4103／4104，全部 0 命中；當時尚未找到 `<archive>`（archive 目錄建立於 2026-11-27 20:51，晚於該輪稽核）。本輪補上此封存副本證據。

### 2.3 判定（reconciliation verdict）

1. **不是正式資料遺失**：op／parent 在 `<internal-root>/data/receipts.sqlite3` 的 60 張表 0 命中；它從未屬正式資料根。正式母帶／收據庫未被本輪或該 op 改動。
2. **不是未知失敗**：原始封存 receipt 顯示 `COMPLETED`；不是 `FAILED`／`CANCELLED`／`REJECTED`。
3. **是「live receipt 被刪、租約因此無法自動結算」**：`host_active` 存的 device／inode 是已刪原檔的身分；即使把封存副本放回原路徑，`receipt_identity()` 也不會相符（會變成 `RECEIPT_FILE_IDENTITY_MISMATCH`），所以不能靠「放回檔案」自動消掉 UNKNOWN。
4. **保留策略不變**：依唯一工作單 P1（`不重送、不釋放`）與 `USER_ABANDONED`（2026-11-27 13:41，使用者回報 task data 已刪）——本輪**不清除** host ledger、不改 paused、不重送。此租約在 host admission 關閉（`LS5_HOST_ADMISSION` 未設）且 `paused=1` 現況下不阻擋新生產；若未來重開 admission，必須先做 §2.4 的一次性 settlement。

### 2.4 安全後續（需授權；本輪不執行）

- 保持現狀（預設）：原租約、`paused=1`、admission disabled；UNKNOWN 永久保留為歷史。
- 若 owner 要清除：以唯讀方式核對封存 DB sha256 `f11270d9…`、op／parent／`is_active=0+COMPLETED`、封存時間與來源 archive manifest；把「archived-copy settlement」寫成獨立 local 收據（不寫正式 DB），再以**經授權的一次性 host ledger maintenance** 把 slot 標成 settled；保留原 ID、archive sha 與不重送證明。**不得**覆蓋／還原回正式資料路徑，**不得**當成新工作重送。

---

## 3. G11｜Windows 工作 `LS5 Managed Production` LastResult=1

### 3.1 事實鏈（fresh；時間為 Asia/Taipei）

| 時間 | 證據 | 內容 |
|---|---|---|
| 09:43:00 | System event 6008（fresh） | 上次關機為意外關機；09:44:17 開機（`LastBootUpTime`）。 |
| 09:44:28 | `Get-ScheduledTaskInfo`（fresh） | 工作 LastRunTime；logon trigger 在登入後啟動任務。 |
| 09:44:28 起 | 任務 XML＋`Start-HostAdmission.ps1`（fresh） | action：`powershell.exe -NoLogo -NoProfile -WindowStyle Hidden -File <wt>/development/Start-HostAdmission.ps1`，cwd＝worktree；腳本設 `LS5_HOST_ADMISSION=1` 等 env，最後 `& $info.python @ls5Args`（`-m studio --data-dir <internal-root>/data --port 18646`），再 `exit $LASTEXITCODE`。 |
| 10:24:29 | harness session `b3024f9b-8d07-4278-ad60-965aafb51625`（fresh，解壓唯讀） | 程序清單顯示 PID 7792（parent 9272）與 9304（parent 7792）皆為 `-m studio --data-dir <internal-root>/data --port 18646` → **任務啟動成功、Studio 正在服務**。 |
| 11:03:42.615 | harness session `9633d30f-9331-4ec4-b58f-0007594eb679`（fresh，解壓唯讀） | 同 session 工具輸出顯示 PID 9272＝`powershell.exe … -File …Start-HostAdmission.ps1`；該 session 執行 `taskkill /PID 7792 /T /F`＋`/PID 9304 /T /F`，輸出 `SUCCESS: … PID 9304 … terminated`／`SUCCESS: … PID 7792 (child of PID 9272) … terminated`／`port closed OK`。其推理文字誤認「這兩個 Studio 是自己 integration suite 啟動的殘留」。 |
| 11:03:46.287 | 同上 | taskkill 工作結束。 |
| 之後 | fresh | 18646 一直沒有 listener；13:1x 驗收探針確認 Studio 關閉；工作維持 LastResult=1。 |

### 3.2 根因（兩層）

1. **直接原因（營運）**：並行驗收工作者以 cmdline／port 比對清理「自己的測試 server」，但 PID 7792／9304 其實是**正式 worktree 的 Managed Production 啟動的 Studio**（其 parent 就是任務 wrapper 9272）。清理前未核對 parent／建立時間／owner，造成誤殺。
2. **訊號語義（工具）**：`Start-HostAdmission.ps1` 是「長駐服務 wrapper」，最後 `exit $LASTEXITCODE` 把 Studio 的**生命期結束碼**當成任務結果；被 `taskkill /F` 終止的子程序 exit code 為 1，所以 LastResult=1 不代表啟動失敗。Task Scheduler 只有 last exit code，沒有「已啟動且健康」的訊號。

### 3.3 受控重現（fresh，未啟動正式 Studio）

- 以修改後腳本的暫存副本（stub child）：
  - stub `sys.exit(7)` → wrapper exit 7，log 有 `start`／`launch`／`exit code=7`。
  - stub `time.sleep(120)`，3 秒後 `taskkill /PID <child> /T /F` → wrapper exit **1**，log 有 `start`／`launch`／`exit code=1 elapsed_s=2.264`。
- 結論：LastResult=1 與「Studio 曾被成功啟動、之後被 kill」完全一致；與「09:44 啟動失敗」不一致（10:24 的 live process 清單已證明啟動成功）。

### 3.4 修正（本輪已提交）

`development/Start-HostAdmission.ps1`：新增 `Write-HostAdmissionLog()`（try/catch，失敗不影響啟動），在 wrapper 開始、launch 前、child 結束時各寫一行到 `%LOCALAPPDATA%/LS5/logs/managed-production.log`（時間、wrapper pid、checkout、data_dir、port、exit code、elapsed）。**行為與 exit code 不變**，只是補營運證據；ASCII、無 BOM、CRLF，`[Parser]::ParseFile` 0 errors；stub／kill 兩種受控測試通過。未啟動正式 Studio、未寫正式資料。

### 3.5 殘留（不改變本次判定）

- 這個工作只有 logon trigger，**沒有健康監看／自動重啟**；Studio 被殺後直到下次登入才會再啟動。若要做到「宿主自動就緒」，需另立授權的營運設計（不得在驗收中偷偷新增第二條啟動路徑）。
- `LastResult` 對長駐服務任務不是健康訊號；判斷健康要看 log＋`http://127.0.0.1:18646/api/about`＋listener。
- 驗收／測試清理紀律：不得用 cmdline／port 片段誤殺非自己啟動的 process；至少核對 parent、creation time、擁有者與是否為 cfg 的正式入口。

---

## 4. G4｜正式 `plugins/state.json` telemetry 寫入

### 4.1 寫入者與觸發鏈（fresh，程式碼＋observed diff）

- 寫入者：`production/plugin_dispatch.py::_record_outcome()`（每次 dispatch 的成功／已載入失敗各記一次）→ `production/plugin_registry.py::record_outcome()`（`@_locked_mutation`）→ `_save_state()`：`state["revision"] += 1`、`updated_at`、寫 `<data-dir>/plugins/state.json`（atomic tmp＋`os.replace`）。
- 排程鏈觸發點：`tools/scheduled_production.py` QC → `production/output_sanity.resolve_transcriber(ctx.data_dir)` → `plugin_dispatch.dispatch(Path(data_dir), "asr.faster_whisper", …)`；成功後寫 `last_outcome`（`ok/capability/attempt/loaded/elapsed_s/settings_sha256/at`）。
- 觀測（reused `<local-workspace>/final-acceptance-fresh/state-{before,after}-s5.json`，fresh 重算 full structural diff）：區間內唯一 plugin 變更是 `asr.faster-whisper.last_outcome`（`at`／`elapsed_s`），`revision 58 → 60`、`updated_at` 跟著變；正式 `receipts.sqlite3` 不變。因為 `_save_state` 每次都 +1，**revision 是 save 次數而非 run 次數**；單次成功排程 run 在 QC 只做 1 次 ASR dispatch，故正常是 +1；58→60 表示該觀測區間有 2 次 dispatch（兩次 run／呼叫），不是單次 run 寫兩次。確切的 run 對應目前無法從收據回溯——這正是揭露缺口。
- 新-work 路徑：`tools/new_work_production.py` 的 RunScope 會把 `--plugins-from` 複製到 run 內（預設來源 `<internal-root>/data/plugins`），正式資料夾本身不寫；因此「new-work 零寫入」在其預設模式下成立。
- S2 與本輪 v2 探針「正式 state.json 不變」成立的原因：它們的 `--data-dir` 指向**唯讀 plugins 複本**（scheduled runner 把 `--data-dir` 同時當 plugins registry 與 receipts 來源）。**不是 P3 之後行為改變**（`record_outcome` 早在 `e3ef4d7` 就有；P3 `8430d77` 只是把 effect 證據面補齊）。

### 4.2 是否預期／授權

- **預期**：`record_outcome` 的 docstring 明示這是 P3 additive 證據（不改 schema、不加表；effect authority 仍在 run receipt 的 `ls5-plugin-effectiveness-v1` 帳本）。
- **屬授權入口**：正式排程入口（`LS5 Scheduled Production`／正式 CLI）本來就是正式 production 入口；寫入的是 plugin registry telemetry，不是母帶／正式 receipts DB，且 additive 不影響既有 plugin 資料。
- **但未揭露**：run receipt／文件沒有記錄這次正式寫入；`tools/scheduled_production.py` 原 docstring 說「The only writes are under --out-root」、`--data-dir` 說明說「read only」——對 plugin registry 而言是錯的。本輪已修正這兩處（行為不變，只改文字），並在 `development/FINAL-ACCEPTANCE-MATRIX.md` §5.2-G4／§5.3 更新。

### 4.3 建議的正式收據欄位（未實作；留待 bounded 工作）

在排程成功／失敗收據加 additive `formal_data_writes`：`{plugin_registry: {path, revision_before, revision_after, plugins:[...]}}`（run 開始前後讀 `revision` 與 diff），讓每次 run 自我揭露正式寫入。因屬 stop-development 的 bounded 收尾、需動 `_success_receipt` 與既有收據驗證（SKIP path 必須接受舊收據缺此欄位），本輪只記錄建議、不實作。

---

## 5. G10｜兩套 producer path 稽核

### 5.1 架構事實（fresh，AST／imports 分析）

| 路徑 | 行數 | 階段機 | 主要契約 | 備註 |
|---|---|---|---|---|
| `production/auto_producer.py` | 3,356 | `INIT→AUDIO_PREP→SUBTITLES→KEYFRAMES→CLIPS→ASSEMBLE→QC→DONE` | Studio queue（`auto_jobs_v1`）、lease／heartbeat、human control pause／cancel／artifact lock、stage plugin 契約與 core fallback | 唯一正式 stage machine；`new_work_production.py` 直接呼叫 `auto_producer.run_job`，不是第三套。 |
| `tools/new_work_production.py` | 3,817 | 無（orchestration client） | story spec／provider story／series gate／S1 voice sanity／S2 audio contract；`RunScope` 寫入限制＋`--plugins-from` 唯讀 plugins 複本 | 用同一 stage machine；差別在輸入來源、QC policy、隔離 data dir。 |
| `tools/scheduled_production.py` | 3,133 | `STORY→SCRIPT→STORYBOARD→SOUND→ANIMATION→EDIT→QC`（自建） | Windows Task Scheduler、不可變已核准 internal sample 來源、run_id／lock／resume、`ls5-scheduled-master/3` receipt | 不連 Studio／ComfyUI／LLM／網路；只在 --out-root 寫 artifacts（但 QC ASR 會寫 plugin registry，見 G4）。 |
| `tools/daily_production.py` | 250 | 無 | daily 入口 → provider story → `new_work_production` → daily receipt | 啟用與否是設定／授權（G2），非新路徑。 |

### 5.2 重疊量化

- 共用內部模組（auto_producer ∩ scheduled）：`production.assemble_comfy`、`production.auto_producer`（scheduled 只用 `FFMPEG_DEFAULT`／`FFPROBE_DEFAULT` 常數）、`production.creative_binding`、`production.output_sanity`、`production.plugin_registry`、`production.review_video_qc`（6 個 module root）。
- 真正重複的維護面（2 套各自實作）：
  1. lock／resume（scheduled 自有 pid-identity lock＋`resume-state.json`；auto_producer 有 job lease／heartbeat／runner token）；
  2. receipt schema／驗證（auto_producer 的 job／delivery receipt vs `ls5-scheduled-master/3`）；
  3. QC 編排（`auto_producer._default_qc` vs `scheduled_production.qc_stage`；底層都走 `review_video_qc`／`output_sanity`，但 policy 不同：new-work 對生成音訊有硬 recognition gate；scheduled 對已核准音訊 advisory）；
  4. stage 詞彙不同（7 vs 8；只有 QC 同名）。
- 沒有重複的業務核心：ANIMATION／EDIT／組裝／探測／delivery verdict 都共用 `assemble_comfy`／`review_video_qc` primitive；scheduled 的 3,133 行大部分是「不可變核准來源的 provenance 驗證／交叉比對」，auto_producer 沒有的必要能力。
- 獨立驗收面：`tests/test_scheduled_production.py`（72,502 B；矩陣 v2 P4 27 passed）＋`tests/test_new_work_production.py`（76,609 B）＋`tests/test_auto_producer*.py` 3 檔；兩條 path 都被 real-acceptance 收據覆蓋（S2／排程 P1／new-work take）。

### 5.3 建議

**保留兩套**，理由：契約本質不同（可變 queue 與人控 artifact vs 不可變已核准來源的 Studio-free 重播；QC 政策因音訊來源不同；一個需要 resume／lease，一個需要 run_id 與 SKIP）。**最小整併提案（bounded，非本輪）**：把「delivery QC 記錄」抽成 `production/review_video_qc.py` 的單一 helper（輸入 probe／decode／color／audio 政策 flags），由 `auto_producer._default_qc` 與 `scheduled_production.qc_stage` 共用，並加一個 parity test 斷言同一 master＋policy 下兩者產生相同 `ls5-delivery-verdict/1` schema／check ids。估計 150–250 行搬移；因目前 A–E 已 PASS、停止非必要開發，且此改動會碰到兩條已驗收交付路徑，本輪只稽核與建議，不動手。

---

## 6. 本輪修正、驗證與殘留

### 6.1 修正（已提交，明確 pathspec）

| 檔案 | 變更 | 性質 |
|---|---|---|
| `development/OPERATIONAL-RECONCILIATION.md` | 本文件 | 新增 docs |
| `development/FINAL-ACCEPTANCE-MATRIX.md` | 更新 G4／G10／G11／G12 條目、§2.4 NOT proven、新增 §5.3 營運對帳 | docs |
| `tools/scheduled_production.py` | 修正「only writes are under --out-root」與 `--data-dir`「read only」宣稱，明列 plugin registry `last_outcome` 寫入；行為不變 | docs-in-code（無行為變更） |
| `development/Start-HostAdmission.ps1` | 新增 start／launch／exit evidence log（try/catch、失敗不影響啟動）；行為與 exit code 不變 | 最小 ops 證據修正 |

### 6.2 驗證

- `tools/scheduled_production.py`：`py_compile` 通過；僅 docstring／help 文字變更。
- `development/Start-HostAdmission.ps1`：`[Parser]::ParseFile` 0 errors；stub exit 7 → wrapper exit 7＋log 3 行；stub sleep＋taskkill → wrapper exit 1＋log 3 行（見 §3.3）；ASCII／無 BOM／CRLF 維持。
- 未跑重型 suite：本輪變更無產品行為差異；G12 無程式變更；G4 只改文字。正式資料前後以唯讀雜湊核對（本次只讀，未寫）。

### 6.3 殘留（不改變 A–E 判定）

- G4：run 收據仍不列正式 plugin telemetry 寫入；建議 additive `formal_data_writes` 欄位（§4.3，未實作）。
- G11：`LS5 Managed Production` 無健康監看／自動重啟；LastResult 不是健康訊號；驗收清理紀律需明文化（不要只憑 cmdline／port 殺 process）。
- G12：host ledger 的 UNKNOWN 租約依工作單保留；清除需授權的一次性 settlement（§2.4）。
- G10：兩套 producer 的 lock／resume／receipt／QC 編排仍是兩套維護面；bounded 整併＋parity test 未做。

---

## 7. 證據索引（節選）

| 證據 | 路徑／識別 | 值 |
|---|---|---|
| host ledger | `%LOCALAPPDATA%/LS5/host-admission.sqlite3` | 40,960 B；sha256 `ffddc4734a1991a0e2a12b53c29563df1d364e133248ec508523ab8708032264`；`host_active` 1 列、`host_control.paused=1` |
| 正式 receipts DB | `<internal-root>/data/receipts.sqlite3` | 86,286,336 B；sha256 `fe746332fb5d0572d0395e310ecad592df1998cab51b5e585c33789a4c5c736f`；op／parent 0 命中（60 表） |
| 封存原始 receipt store | `<internal-root><archive>/<archive>/07_Test_Artifacts/a former voice-QC package/a former test work-ep02-continuous-qc-20261124/data/receipts.sqlite3` | 90,112 B；sha256 `f11270d94026ba6b46c38377c45e723115196292324e04b983573f2eb1274ab8`；op `COMPLETED`、parent 對應 |
| G11 session（啟動證據） | `<user-profile>/<harness>/sessions/--D-LS5--/b3024f9b-8d07-4278-ad60-965aafb51625/session.v4.jsonl.zstd` | 10:24:29 process 清單：PID 7792（parent 9272）／9304 serving 18646 |
| G11 session（taskkill 證據） | `<user-profile>/<harness>/sessions/--D-LS5--/9633d30f-9331-4ec4-b58f-0007594eb679/session.v4.jsonl.zstd` | 11:03:42.615 taskkill 7792/9304；9272＝`Start-HostAdmission.ps1` wrapper |
| G11 受控重現 | 本輪 stub 測試（檔案已刪） | killed child → wrapper exit 1；log `start`／`launch`／`exit code=1 elapsed_s=2.264` |
| G4 state 快照 | `<local-workspace>/final-acceptance-fresh/state-{before,after}-s5.json` | rev 58→60；唯一 plugin diff＝`asr.faster-whisper.last_outcome` |
| G12 封存判讀證據 | 同封存目錄 `decision.json`／`speech/dual.json`／`data/logs/ce5134a6-….log` | decision `WINDOWS_VERIFIED`；speech dual `FAIL`（cue-18380）＝當時 QC 判定，非資料遺失 |

## 8. 邊界重申

本輪：未寫 `<internal-root>/data`（receipts DB／plugins state／母帶）；未寫 host ledger；未清除租約；未建立／啟用 Windows 工作；未重啟 18646；未發布／未 release；未改 accepted masters；未新增 DB／scheduler／state store。G12 的封存副本只以 `mode=ro` 讀取，未複製回 live 路徑。
