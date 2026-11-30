# RESULT｜排程 runner 中斷續接與 stale lock 自動回收（G3／R4）

- 日期：2026-11-30（Asia/Taipei）
- Worktree：`<local-workspace>\<probe-workdir>\wt`，分支 `<internal-branch>`
- 基準：`b500a623d28e9f28ce2de575c74e9020186e6f68`（integrated baseline）
- 變更檔：`tools/scheduled_production.py`（+747/−36）、`tests/test_scheduled_production.py`（+433）
- 性質：只修排程正式 runner 的中斷／鎖；未改正式資料、release、母帶、publish，未新增第二套 scheduler／DB。

## 1. 結論

排程 runner 現在具備：**dead／recycled owner 的 stale lock 自動回收（有證據）**、**活躍 owner 仍拒絕重複觸發**、以及**每個 stage 的 checkpoint 續接**。中斷後再觸發會從最後已提交的 stage 續接，不再整段重做；已完成之合法收據與母帶照舊走 SKIP，不會被覆寫。

真實 fresh 驗收（隔離 run root、無人工解鎖）：
1.3 s 殺掉排程（ANIMATION）→ 立即重跑：`LOCK recovered reason=owner-dead`、`resume mode=resumed start_stage=ANIMATION skipped=[STORY,SCRIPT,STORYBOARD,SOUND]`、exit 0、master 613,641 B sha256 `9de17535…`（與中斷前已驗收母帶位元相同）。
2.6 s 殺掉排程（EDIT）→ 立即重跑：續接 `start_stage=EDIT`、已提交 3 個 clips sha 全部保留、master 同樣 `9de17535…`。
活躍中的 runner 被重複觸發時仍 `FAIL stage=LOCK failure=run_locked`（owner-alive）；完成後重複觸發為 SKIP，母帶 sha／bytes／mtime 與收據 sha 均不變。

## 2. 重現（修正前，baseline `b500a62`）

隔離 out-root `<local-workspace>\<probe-workdir>\probe\repro-before`，來源 `<local-workspace>\<series-workdir>`，資料為正式 `<data-dir>/plugins` 的隔離複本（正式資料未寫入）。

- 1.3 s 時 `taskkill /T /F` 整棵 process tree（`alive_at_kill=True`）。
- 殘留鎖：`{"pid": 16712, "at": "2026-11-30T05:28:22+00:00"}`，age 1.4 s，pid 已死。
- 殘留 run dir：`logs.txt`、`source-manifest.json`、`audio/`、`evidence/audio-contract.json`、`plugin-stages/keyframes/shot-1..2.mp4`、`shot-3.partial.mp4`（48 B）；無 master。
- 立即重試：`FAIL stage=LOCK failure=run_locked error=another scheduled run holds …lock (2s old)`、exit 1。

根因有兩層：
1. 舊 lock 只寫 `pid`＋`at`，判定 stale 只用 `mtime > LOCK_STALE_SECONDS（7200 s）`，不檢查 pid 是否存活，也不檢查 pid 是否被重用；死程序留下的鎖會阻擋 2 小時。
2. 舊 `_prepare_run_dir` 在取得鎖後無條件刪除 `clips/audio/plugin-stages/stage/master/evidence`，且沒有 per-stage 提交點，因此只有「完成品 SKIP」與「整段重做」兩種結果；中斷後的正式 stage 證據完全沒有可續接的 state。

## 3. 修正

### 3.1 鎖（`ls5-scheduled-run-lock/1`）

- Payload：`pid`、`process_created`（Windows `GetProcessTimes` FILETIME identity；PID 重用時會不同）、`run_id`、`token`、`started_at`、`created_at`。
- Staleness 判定（`_lock_staleness`）：
  - `owner-dead`：pid 不存在／已結束 → **立即**可回收（不再等 2 小時）。
  - `owner-recycled`：pid 存活但 process creation identity 不符 → 立即可回收。
  - `ownerless-expired`：payload 損毀／空檔且 age > `LOCK_OWNERLESS_GRACE_SECONDS`（30 s）；young 的不可讀鎖先視為持有，避免與剛建立的鎖競態。
  - `max-age-exceeded`：owner 看似存活但 age > `LOCK_STALE_SECONDS`（2 h）→ bounded timeout 回收；正常 run 受 `DEFAULT_TIMEOUT_S=1800 s` 限制，不可能合法持有超過此上限。
  - `owner-alive`：存活且 identity 相符 → 維持 `run_locked`，錯誤訊息帶 pid／run_id／原因／age。
- 回收安全性：`<lock>.recover` 以 `O_CREAT|O_EXCL` 當單一回收者 guard；先寫入 write-ahead 證據到 `<out-root>/lock-recovery.log`（schema `ls5-scheduled-lock-recovery/1`，含舊 payload、reason、age、owner、recovered_by_pid），再以「bytes 與觀察值完全相同」的 CAS 才 unlink；若期間被其他 runner 換鎖就不刪。
- 釋放（`_release_lock`）：只刪 token 相符的自有鎖，Windows sharing violation 有界重試；即使本程序曾被判定過期而被別人接手，也不會誤刪新 owner 的鎖。
- SKIP 路徑（`_recover_orphan_lock`）：合法完成收據＋master 解碼驗證通過後，才清掉該 run 的 orphan stale lock；活躍鎖不動。

### 3.2 Stage checkpoint／續接（`ls5-scheduled-resume/1`）

- 每個 stage 成功後原子寫入 `run-<id>/resume-state.json`（tmp＋`os.replace`）：run_id、script_version、source manifest sha、delivery color、completed ordered prefix、各 stage result、重建後續 stage 所需 context（shots、approved_source_sha256、audio_cues）與該 stage 產物的 sha256/bytes snapshot。
- 重跑時（對應 `_resume_plan`）：
  - 驗證 state schema／script_version／run_id／source manifest／delivery color／completed 為合法 prefix。
  - 逐一驗證已提交 stage 的產物 snapshot；`SOUND` 需完整 audio 檔、`ANIMATION` 需三支 clip 且 sha 與 result 相符、`EDIT` 需 master sha 與 result 相符。產物缺失／被改寫 → 從該 producer stage 重跑（不是整段）。
  - 驗證 context 足以支撐剩餘 stage（SOUND 起需 shots；ANIMATION 起需 approved hashes；QC 起需 audio cues）。不合格 → clean full rerun，原因寫入 `logs.txt`。
  - `_prepare_resume_dir` 只刪未提交 stage 的輸出（audio／clips／plugin-stages／stage／master／QC evidence），已提交的 clips 與 master 保留。
  - 全部 7 stage 已提交但收據尚未寫入（最後一步被殺）→ 只 finalize 收據，不重跑任何 stage（`resume=finalized_receipt`）。
- 收據新增 additive `resume` block：`mode`（fresh／resumed／finalized_receipt）、`attempt`、`start_stage`、`skipped_stages`、`previous_started_at`、`lock_recovered`；失敗收據同樣帶 `resume`，讓狀態清楚可稽。
- 成功寫入收據後移除 `resume-state.json`（收據即最終 commit point）；合法收據的 SKIP 路徑完全不變，仍不重算、不覆寫 master／收據。
- 既有 `receipt_problems`、`ls5-scheduled-master/3`、`SCRIPT_VERSION=ls5-scheduled-production/4` 均未變；舊收據仍可讀。

## 4. 測試

新增 13 個測試（`tests/test_scheduled_production.py`，原 14 個共 **27 passed**）：

1. `test_process_kill_leaves_stale_lock_and_rerun_resumes`：子程序在 ANIMATION 硬退出（`os._exit`，跳過 finally）→ 死 pid 鎖＋partial dir；重跑自動回收鎖、只續接 ANIMATION、STORY..SOUND 以 monkeypatch 證明不再呼叫、收據 resume=resumed、master 可解碼、來源 manifest hash 不變、收據無 resume-state、recovery evidence 正確。
2. `test_live_pid_lock_still_refuses_a_duplicate_trigger`：活躍且 identity 相符的鎖 → exit 1 `run_locked`（owner-alive），鎖不被刪、無 run dir；owner 釋放後同觸發成功。
3. `test_recycled_pid_lock_is_recovered_by_process_identity`：pid 存活但 creation identity 被改 → owner-recycled 自動回收。
4. `test_unreadable_lock_is_bounded_young_held_expired_recovered`：空／損毀鎖 young 時拒絕，超過 grace 後 bounded 回收。
5. `test_over_age_ceiling_live_looking_lock_is_bounded`：存活 owner 超過 hard age ceiling → max-age-exceeded 回收。
6. `test_kill_before_first_stage_commit_recovers_lock_and_reruns`：尚未有 checkpoint 的早期中斷 → 自動回收鎖＋fresh 完成。
7. `test_process_kill_during_edit_resumes_without_rerendering`：EDIT 中斷 → 保留已提交 clips、不重跑 ANIMATION；resumed master 與未中斷 run 位元相同。
8. `test_corrupted_committed_clip_restarts_at_its_producer`：committed clip 被改 → 從 ANIMATION 重跑一次，不信任壞 bytes。
9. `test_kill_after_last_stage_commit_only_finalizes_the_receipt`：7 stage 已提交、收據未寫 → 全部 stage 函式設為不可呼叫仍能 finalize 合法收據。
10. `test_failed_run_resumes_from_its_failed_stage`：確定性失敗（無 plugin）後補上 plugin → 從 ANIMATION 續接，不重做 STORY..SOUND。
11. `test_skip_path_reclaims_an_orphaned_lock_of_a_completed_run`：完成後才被殺留下的 orphan lock → SKIP 同時回收鎖，master／收據 bytes 不變。
12. `test_duplicate_trigger_is_idempotent_and_preserves_accepted_results`：完成後重複觸發 SKIP，母帶 sha／mtime、收據 bytes、來源 hash 全不變。
13. `test_release_lock_never_deletes_a_newer_owner`：token 不符時不刪別人的鎖。

回歸（全部在隔離 worktree 執行）：

| 測試 | 結果 | 證據 |
|---|---|---|
| `tests/test_scheduled_production.py` | **27 passed** | `probe/tests-scheduled.log` sha256 `5bd4746e…` |
| `tests/test_creative_binding.py` | **14 passed** | `probe/tests-creative-binding.log` sha256 `c611f73c…` |
| control／lease 回歸：`test_auto_producer_safe_control`、`test_auto_producer_control`、`test_plugin_install_tx`、`test_managed_scheduler`、`test_auto_producer` | **54 passed, 1 failed（既有，非本切片）** | `probe/tests-control-lease.log` sha256 `a393213b…` |
| 上述失敗在乾淨 baseline `b500a62` 重現 | `test_ms02_priority_order_isolation_and_gemini_auto_preprod_dedup` 1 failed／2 passed | `probe/tests-managed-scheduler-baseline-b500a62.log` sha256 `6fb19318…` |
| `ruff check --config <internal-root>\ruff.toml`（兩變更檔） | All checks passed | `probe/ruff.log` sha256 `a4443afd…` |

## 5. 真實 fresh probe（無人工解鎖）

環境：`python`、`LS5_RUNTIME_ROOT=<runtime-dir>`、來源 `<local-workspace>\<series-workdir>`、資料根為正式 `data\plugins` 的隔離複本（正式 `<data-dir>` 未寫入）、out-root 全在 `<local-workspace>\<probe-workdir>\probe\`。

| Probe | 結果 |
|---|---|
| P0 clean run | exit 0、10.36 s、master 613,641 B sha256 `9de17535b1b9429afa771c7d838918124cde809145f002504f2eddb17db02ba5`；`resume=fresh`；鎖與 resume-state 已清 |
| P1 1.3 s kill（ANIMATION）→ 立即重跑 | 舊鎖 pid 8896 dead、age 1.4 s；重跑 `LOCK recovered reason=owner-dead age_s=1.667`、`start_stage=ANIMATION skipped=[STORY,SCRIPT,STORYBOARD,SOUND]`、exit 0、master 同 sha；第二次 log 對四個已完成 stage 只有 RESUME skip，未重做 |
| P2 2.6 s kill（EDIT）→ 立即重跑 | 舊鎖 dead、age 2.95 s；`start_stage=EDIT skipped=[…,ANIMATION]`；3/3 clips sha 前後相同；master 同 sha；exit 0 |
| P3 活躍鎖＋重複觸發 | 活躍 owner 時 duplicate exit 1 `run_locked`（pid 16136, owner-alive）；owner exit 0；完成後 duplicate exit 0 SKIP，master sha／bytes／mtime 與收據 sha（`e82a0961…`）不變 |

證據（本機，未提交）：
- `<local-workspace>\<probe-workdir>\probe\PROBE-NOTES.md` sha256 `5b114094a1851b1b0f538cbd9660b68351dd63be7f9faa9d7a39b9e50207965a`
- P1：`fixed-interrupt.first.stdout.log`（sha256 `91763215…`）、`fixed-interrupt.second.log`（sha256 `58deeb13…`）、`fixed-interrupt\lock-recovery.log`（sha256 `9e55bee8…`）
- P2：`fixed-interrupt-edit.first.log`（sha256 `fa07e655…`）、`fixed-interrupt-edit.second.log`（sha256 `70340f20…`）、`fixed-interrupt-edit\lock-recovery.log`（sha256 `5b81524e…`）
- P3：`fixed-live.duplicate.log`（sha256 `fa324c63…`）、`fixed-live.skip.log`（sha256 `05f7e655…`）、`fixed-live.first.stdout.log`（sha256 `c5bbbb32…`）
- 修正前重現：`repro-before.stdout.log`（sha256 `116f6ce8…`）
- 邊界核對：正式 `<data-dir>/plugins\state.json` 在全部 probe 期間維持 revision=60、mtime `2026-11-30T05:17:44Z`（05:28–05:36 的 probe 未寫入）；正式 `<data-dir>/receipts.sqlite3` mtime 仍 `2026-11-29T15:17:24.7Z`。只有隔離複本被 ASR telemetry 寫入（revision 70）。

## 6. 殘留（residual）

- **Stage 級、非 sub-stage 續接**：若在 ANIMATION 或 EDIT 中途被殺，該 stage 會整段重跑（ANIMATION 重渲染；EDIT 由已提交 clips 重新 encode），已完成的前置 stage 不重做。若要 sub-stage 續接需 plugin/encoder 內部 checkpoint，超出本次 bounded 範圍。
- **Hard age ceiling 的理論競態**：存活且 identity 相符的 owner 超過 `LOCK_STALE_SECONDS=7200 s` 仍會被回收；正常 runner 有 1800 s run budget，不可能合法超過，故實務上不會發生，但仍是「以時間換保證」的 bounded 策略。
- **單機 out-root 鎖**：lock／guard 為本機檔案 CAS，不支援多主機共用同一 out-root 的分散式鎖；目前排程為單機 Task Scheduler，符合現況。
- **證據寫入為 best effort**：`lock-recovery.log` 寫入失敗不會阻止回收（out-root 不可寫時 run 本身也會失敗），但收據 `resume.lock_recovered` 仍會記錄本次回收。
- **Identity 查不到時保守視為存活**：`GetProcessTimes` 失敗時只靠 age ceiling，不會誤殺可能的活躍 runner。
- **既有無關失敗**：`tests/test_managed_scheduler.py::test_ms02_...` 在乾淨 `b500a62` 同樣失敗（見上表），與本切片無關。
- 未驗：多日連續無人值守、跨主機共用 out-root、真實停電／休眠喚醒。

## 7. 重現命令

```powershell
cd <local-workspace>\<probe-workdir>\wt
$env:PYTHONUTF8='1'; $env:LS5_RUNTIME_ROOT='<runtime-dir>'
$probe='<local-workspace>\<probe-workdir>\probe'
# 乾淨跑
& python -X utf8 -B tools\scheduled_production.py `
  --data-dir "$probe\data" --source-dir <local-workspace>\<series-workdir> `
  --out-root "$probe\verify"
# 中斷：啟動後 1.3 s taskkill /T /F，再立即重跑同一命令（不要刪 lock）
```

測試：`python -m pytest tests\test_scheduled_production.py -q --basetemp <temp>`
