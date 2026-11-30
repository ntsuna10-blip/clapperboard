# RESULT — 真實局部修復（G5/R3）：單鏡產物失效→只重算受影響階段與下游，保留已驗收成果

日期：2026-11-30（Asia/Taipei）
基準 worktree：`<integrated-worktree>`（分支
`<internal-branch>`，工作前 HEAD `b500a62`）。本輪只在本機 `.local` 臨時 run
dir 與可丟棄 clone 上操作：**未寫正式 `<data-dir>`、未修改已驗收 take1、未發布、未呼叫
付費 API、未新增依賴**。

性質：G5/R3 由「測試級修復」補成**真實局部修復**。不是第二套 scheduler／DB：新增的最小入口
`tools/new_work_production.py repair` 重用既有 `artifact_action(reject)` 失效cascade、既有
`run_job` 執行租約、既有 artifact fence／CAS 與既有 plugin dispatch；生產程式只加「把
stage 請求縮到受影響 shot」的 `only_shots` 參數。

## 0. 結論先看

| 項 | 判定 | 一句話 |
|---|---|---|
| 真實局部修復（R3） | **PASS**（本機驗收） | clone 已驗收 take1 → 截斷 `CLIPS:shot-02`（2048 B，sha `a39a6b60…`）→ `repair` 9.62 s：只跑 **CLIPS→ASSEMBLE→QC**，AUDIO_PREP／SUBTITLES／KEYFRAMES 產物 sha256 與 mtime 全不變，Blender 只重渲染 scene shot-2，修復後 clip 回復 accepted sha `56f57314…`、母帶回復 accepted sha `b03b6f51…`、delivery verdict **9/9 PASS**、`formal_completed_verification=PASS`。 |
| 中斷安全 | **PASS**（本機驗收） | 修復進行 3.55 s 時 `taskkill /T /F` 殺整個 process tree（5 processes）：job 留 RUNNING/CLIPS＋lease、corrupt bytes 進 `rejected-artifacts`、accepted 母帶未動；立即重跑被拒 `REPAIR_LEASE_HELD`（exit 2，1.44 s，狀態不變）；lease 117.48 s 到期後同一命令 **resume**（10.97 s），仍只跑 CLIPS→ASSEMBLE→QC，母帶與 verdict 回復 PASS。 |
| 計費／交付 | **PASS** | `paid_receipts_v1` 0→0、job `cost_usd` 0→0、`allow_paid_apis=false`、`comfy_used=false`、`llama_cpp_used=false`。 |
| R7（effect＝品質變好） | **仍未驗** | 本輪只補 R3 局部修復；R7 需要獨立的品質判準與比較，未宣稱。 |

## 1. 實作（最小入口，無第二 scheduler／DB）

### 1.1 `production/auto_producer.py`（+27／−5 行）

- `_plugin_stage_request(job, data_dir, stage, *, only_shots=None)`：把 timeline 的
  `shots`（與 `creative_binding` 的 creative rows）縮到指定 shot；非指定 shot 不在請求內，
  `num_shots/total_frames` 同步縮小。正常 pipeline 不傳此參數，行為與位元不變。
- `_plugin_capable(target, core, *, only_shots=None)`：stage 模式把 `only_shots` 傳給
  request builder；capability 模式（caller 自帶 request）明確拒絕 `only_shots`，避免猜測。
- 既有 `artifact_action(reject)`、`_ArtifactFence`、`quarantine_rejected`、
  `_mark_stages_stale`、`run_job`／lease／CAS 全部原樣重用，沒有改語義。

### 1.2 `tools/new_work_production.py`（repair 入口）

```text
python tools/new_work_production.py repair --run-dir <RUN_DIR> --artifact CLIPS:shot-02 \
    [--expect-sha256 <觀察到的壞 bytes sha256>]
```

- `repair_run(run_dir, artifact_id)`：單 job run dir、workspace 必須在 run dir 內、artifact
  必須存在於 `list_artifacts()`；`locked/adopted` 直接拒絕（**不覆寫人工已驗收產物**）；
  live lease 直接拒絕。
- **COMPLETED 且 bytes drift**：先以 artifact revision 做 CAS 的
  `artifact_action(action="reject")` → 既有 cascade 標記 stale（CLIPS→ASSEMBLE→QC）、job
  回到 `QUEUED`／stage=CLIPS；之後 `run_job` 從該 stage 起跑。stage 邊界的
  `quarantine_rejected` 把壞 bytes 原樣移到 `rejected-artifacts/`（不刪）。
- **QUEUED／FAILED／expired RUNNING**：視為中斷中的同一次修復，直接 resume 已持久化的
  stage，**不二次 reject**（artifact revision 證明只增加了一次 content replacement）。
- 修復階段：CLIPS／KEYFRAMES 以 `plugin_stage_executor(..., only_shots=[shot])` 走既有
  plugin dispatch（創意 binding 同集合）；ASSEMBLE 重建原 run 的 music-bed mix（讀
  `inputs/music/music.json`＋原 receipt gain）；QC 仍走 `_default_qc`。正常 run 的
  executors 完全不變。
- 收尾：`verify_completed_delivery` 重新解碼母帶、核對 delivery receipt；repaired
  artifact 的 sha256 必須等於 artifact control 記錄；**before/after 快照**所有 controlled
  artifacts＋inputs（story/plan/timeline/subtitles/dialogue wav/music bed）＋master＋
  `paid_receipts_v1`；只要 repaired artifact 與其 downstream 以外有任何 content 或 mtime
  變動即 `REPAIR_SCOPE_VIOLATION`（fail closed）。
- Evidence：`<RUN>/evidence/repair-<artifact>.json`（`ls5-local-repair/1`）與
  `evidence/repair-<artifact>-stages.json`；`StageRecorder` 增加可選路徑，repair 不覆寫
  accepted `evidence/stages.json`。
- 支援的 artifact：`AUDIO_PREP:timeline`、`SUBTITLES:subtitles`、
  `KEYFRAMES:shot-NN`、`CLIPS:shot-NN`、`ASSEMBLE:delivery`；shot 級只對
  KEYFRAMES／CLIPS 做 `only_shots` 縮減。

## 2. 情境 A：真實局部修復（A-local-repair-corrupt-clip）

做法：把 `<voice-workdir>-music-final\take1`（accepted：master
`b03b6f51…`、verdict 9/9）完整複製到 `<local-workspace>\local-repair-acceptance\scenario-a\take`，
把 run dir 內 DB／JSON 的絕對路徑 rebase 到 clone（binary 產物不動）；確認 clone 的兩支
clip 與 master sha 與原 take 相同後，將 `clips/shot-02.mp4` 截斷為前 2048 bytes
（accepted 486,469 B → sha `a39a6b6074f9e6a0615c5bd78ff2ff284818f5ee71f5ae99c853009dc45bdd62`；
ffprobe 無效），再執行 repair 命令。**take1 本身未被修改**（只讀 copy 來源）。

### 2.1 受影響階段與重算範圍

| 觀測 | 值 |
|---|---|
| job | `nw-20261130-022158-bd67dd`（clone） |
| reject cascade | `stale_stages=[CLIPS, ASSEMBLE, QC]`、`status=QUEUED`、`stage=CLIPS` |
| **實際執行階段** | **CLIPS、ASSEMBLE、QC**（evidence `stage_records` 同名） |
| **未執行階段** | **AUDIO_PREP、SUBTITLES、KEYFRAMES** |
| 執行時間 | CLI wall 9.62 s（evidence `elapsed_s=8.861`） |
| job revision | 20 → 34（CAS 寫入，含 reject/lease/fence） |
| artifact revision | 1 → 3（reject +1、content replacement +1） |
| Blender scene shot | before `["shot-1","shot-2"]` → after `["shot-2"]`（`blender-result.json`） |
| shot-1 frame 目錄 | 138 張、first/last mtime 完全不變 → 未重渲染 |
| shot-2 frame 目錄 | 116 張，mtime 全部翻新 → 只重渲染這一個 scene shot |

### 2.2 前後 sha256 與檔案範圍（accepted 成果保留證明）

| 檔案 | before | after | 判定 |
|---|---|---|---|
| `clips/shot-02.mp4` | `a39a6b60…`（2048 B，corrupt） | **`56f57314…`（486,469 B）＝accepted sha** | 修復 |
| `clips/shot-01.mp4` | `f7b2f16b…` | 同 sha、同 mtime | 未動 |
| `inputs/timeline.json`（AUDIO_PREP） | `24867a21…` | 同 sha、同 mtime | 未動 |
| `inputs/subtitles.json`（SUBTITLES） | `9c56ab2a…` | 同 sha、同 mtime | 未動 |
| KEYFRAMES:shot-01/02（`keyframes/*.png`） | 不存在（本 take 的 npr KEYFRAMES 以 clips 形式 materialize） | 不存在、狀態不變 | 未動 |
| `plugin-stages/keyframes/*.mp4` | 原 sha/mtime | 同 sha、同 mtime | 未動 |
| 4 句 dialogue WAV（4 檔） | 原 sha/mtime | 同 sha、同 mtime | 未動 |
| `inputs/music/bed.wav`／`music.json` | 原 sha/mtime | 同 sha、同 mtime | 未動 |
| **母帶** `delivery/<job>.mp4` | **`b03b6f51…`（2,079,972 B）** | **同 sha（byte-identical 重建）** | 重寫但等值 |
| `delivery/delivery-receipt.json` | 原 receipt | sha 變；除 clone 的 `final_mp4` 絕對路徑外所有欄位相同（同 sha256/bytes/verdict） | downstream 重寫 |
| `plugin-stages/clips/blender-result.json`、`creative.json` | 兩 scene shot | 只剩 scene shot 2（repair render 的 stage 輸出） | downstream 證據 |
| `plugin-stages/clips/shot-2.mp4` | 原 sha | 同 sha（deterministic re-encode）、mtime 更新 | 重寫但等值 |
| `rejected-artifacts/CLIPS-shot-02-a39a6b6074f9.mp4` | 不存在 | `a39a6b60…`、2048 B | corrupt bytes 保留 |

Evidence 交叉核對：`content_changed` 恰為
`[jobs/.../clips/shot-02.mp4, jobs/.../delivery/delivery-receipt.json,
jobs/.../plugin-stages/clips/blender-result.json, jobs/.../plugin-stages/clips/creative.json]`；
`rewritten` 只有 `jobs/<id>/plugin-stages/clips/shot-2.mp4`；其餘 18 個受監控檔案 `unchanged`；
`upstream_artifacts` 4 筆全部 `mtime_unchanged=true`；repair 對 scope 外變更會
`REPAIR_SCOPE_VIOLATION` fail closed。

### 2.3 交付與計費

| 項 | 值 |
|---|---|
| delivery verdict | **ok=true、9/9 PASS**（video/frames/fps/duration/audio/black/quiet/freeze/color） |
| formal completed verification | **PASS**（`verify_completed_delivery` 重新解碼） |
| 母帶 ffprobe（獨立） | h264 1080×1920＋aac、duration 10.583333 s |
| paid_receipts_v1 | 0 → 0 |
| job cost_usd／allow_paid_apis | 0.0 → 0.0／false |
| provider／paid calls | 0／0；`comfy_used=false`、`llama_cpp_used=false` |
| 原始 corrupt 證據 | `quarantine.sha256=``a39a6b60…`、2048 B |

Evidence（sha256 已核對）：
- `<local-workspace>\local-repair-acceptance\evidence\scenario-a\repair-CLIPS-shot-02.json`
  （`c9debf22…`）
- `...\repair-CLIPS-shot-02-stages.json`（`d874586f…`）
- `...\scenario-a-summary.json`（`26cd7116…`，25/25 checks PASS，failed=[]）

## 3. 情境 B：中斷安全與 resume（B-interruption-safety）

做法：第二份 clone、同樣截斷 `CLIPS:shot-02` 後啟動 repair，於 3.55 s 以
`taskkill /PID <pid> /T /F` 殺整個 process tree（實際終止 5 個 process），再觀察狀態。

| 觀測 | 值 |
|---|---|
| 中斷後 job | `RUNNING`、stage `CLIPS`、job_revision 23、lease 至 `2026-11-30T05:49:10Z`（既有 120 s 租約，未修改） |
| 中斷後 artifact | `rejected=true`、revision 2、`exists=false`、`stale=true`；`rejected-artifacts/CLIPS-shot-02-a39a6b6074f9.mp4` 保有 corrupt sha `a39a6b60…` |
| 中斷後 stale | `[CLIPS, ASSEMBLE, QC]` |
| 中斷後母帶 | 仍為 accepted `b03b6f51…`（2,079,972 B）**未被破壞** |
| 殘留 process | kill 後無 Blender 子程序（`tasklist` 檢查） |
| 立即重跑 | exit 2、`REPAIR_LEASE_HELD`、1.44 s；job_revision／lease／master 完全不變（拒絕不改狀態） |
| lease 到期 | 等待 117.48 s |
| resume | exit 0、`mode=resume`、`prior_status=RUNNING`、`prior_stage=CLIPS`、10.97 s |
| resume 重算 | 仍只 **CLIPS／ASSEMBLE／QC**；AUDIO_PREP／SUBTITLES／KEYFRAMES 未跑 |
| resume 結果 | clip 回復 `56f57314…`、母帶 `b03b6f51…`、verdict 9/9 PASS、formal verification PASS、upstream artifact mtime 不變、job_revision 23 → 35 |
| 二次 reject | **沒有**：證據 `start.mode=resume` 且 artifact revision 只增加一次 content replacement |

Evidence：
- `...\evidence\scenario-b\repair-CLIPS-shot-02.json`（`901f9e9d…`）
- `...\repair-CLIPS-shot-02-stages.json`（`d91dd086…`）
- `...\scenario-b-summary.json`（`e181a28d…`，25/25 checks PASS，failed=[]）

## 4. 測試

- 新增 `tests/test_local_repair.py`（7 tests，注入 executors 的 orchestration 契約）：
  `python -m pytest tests/test_local_repair.py -q` → **7 passed**。
  覆蓋：valid artifact 拒絕修復；只重算 corrupt shot＋downstream 且上游零改動；locked
  artifact 拒絕；live lease 拒絕；中斷（quarantine 後檔案消失）resume 不二次 reject；
  scope 外變更 fail closed；`only_shots` request 縮減與 normal request 不變。
- 受影響回歸：`tests/test_auto_producer_control.py`、`test_auto_producer_safe_control.py`、
  `test_creative_binding.py`、`test_stage_plugin_contract.py`、
  `test_capability_discovery.py`、`test_plugin_dispatch.py` → **81 passed**；
  `tests/test_auto_producer.py`＋`tests/test_new_work_production.py` → **52 passed**。
- `ruff check production/auto_producer.py tools/new_work_production.py
  tests/test_local_repair.py` → **All checks passed**。
- 兩個真實情境的 CLI exit code：A=0、B 第一次立即重跑=2（LEASE_HELD）、B resume=0。

## 5. 重跑方式

```powershell
# 1) clone accepted take1 到 .local（不改 take1）並 rebase 絕對路徑
python <local-workspace>\local-repair-acceptance\run_scenario_a.py
# 2) 中斷安全（背景執行，含 ~117 s lease 等待）
python <local-workspace>\local-repair-acceptance\run_scenario_b.py
# 3) 純程式修復（對任一 run dir；artifact 必須是 list_artifacts 的 id）
python tools/new_work_production.py repair --run-dir <RUN_DIR> --artifact CLIPS:shot-02
```

## 6. 殘留與邊界

- **R7 未驗**：本輪只證明局部修復與中斷安全；「effect 是否代表品質變好」仍無判準。
- **KEYFRAMES 級 shot 修復未在真實產物上跑**：本 take 的 KEYFRAMES 由
  `npr.illustration` 以 clips 形式 materialize（`keyframes/*.png` 不存在），真實情境只驗
  CLIPS 級；程式路徑支援兩者，但 KEYFRAMES 真實案例待有 keyframe 檔的 run。
- 本輪驗證的 resume 中斷點在 CLIPS；ASSEMBLE／QC 中斷走同一 stage machine 與 lease，未
  另外注入。
- clone 會讓 delivery-receipt 內的 `final_mp4` 絕對路徑改變（本輪已用「除該欄位外全等」
  核對）；對同一 run dir 的原地修復不會有此差異。
- repair 依 run dir 內既有 auto job（單 job）；多 job run dir 會
  `REPAIR_JOB_AMBIGUOUS`，需先分離。
- plugin dispatch 會更新 clone 內 `plugins/state.json` 的 `last_outcome` telemetry（run dir
  內、非 accepted artifact）；**正式 `<data-dir>/receipts.sqlite3` 未寫入**（本輪前後 mtime
  仍為 2026-11-29 23:17:24），正式資料零寫入其餘亦同。
- 本輪期間 worktree 內有並行工作者未提交的 plugin 變更（`plugin_resources` 等）；本輪
  commit 以明確 pathspecs 只含本輪檔案，未納入、未覆寫他人變更。
- 未宣稱：多鏡同時失效的批次修復、跨 run 修復、GPU 競爭下的耗時、R4 的 stale lock 行為
  （本輪等待既有 120 s lease 到期，未改 `LEASE_SECONDS`）。

## 7. Commit 與 detached-tree 重驗（`782f9ff`）

- 修復 commit：`782f9ffbb83a22c298df5728bf90cf88d1a3bbc8`（分支
  `<internal-branch>`），5 個明確 pathspecs：
  `production/auto_producer.py`、`tools/new_work_production.py`、
  `tests/test_local_repair.py`、`RESULT-local-repair.md`、
  `development/FINAL-ACCEPTANCE-MATRIX.md`。本輪期間 worktree 內有並行工作者未提交的
  plugin 變更（`plugin_resources` 等）；commit 以乾淨 blob 只含本輪內容（已核對 staged
  tool 無 `plugin_resources`），他人變更原樣保留在 working tree、未提交、未覆寫。
- 以 `git worktree add --detach <tmp> 782f9ff` 在乾淨 detached tree 重跑同一驗收：
  - `python -m pytest tests/test_local_repair.py -q` → **7 passed**；另在同一 detached tree
    重跑 8 個受影響測試檔（`test_auto_producer`、`test_new_work_production`、
    `test_auto_producer_control`、`test_auto_producer_safe_control`、
    `test_creative_binding`、`test_stage_plugin_contract`、
    `test_capability_discovery`、`test_plugin_dispatch`）→ **133 passed in 88.78 s**。
  - 同一個 scenario A（clone accepted take1 → 截斷 `CLIPS:shot-02` → repair）→
    **9.48 s、25/25 checks PASS**：仍只跑 CLIPS→ASSEMBLE→QC、修復 clip 回復
    `56f57314…`、母帶回復 `b03b6f51…`、verdict 9/9 PASS、formal verification PASS、
    job_revision 20→34。
  - 並行 G13 commit（`ffbcb3f`／`c25a5e8`，resource contract／plugin preflight）之上再以同一
    scenario A 對 branch HEAD 重跑：**9.66 s、25/25 checks PASS**，scope／SHA 與上相同
    （證據 `<local-workspace>\local-repair-acceptance\head-check\evidence\scenario-a\scenario-a-summary.json`，
    sha256 `e39dd499…`）→ 修復入口與 G13 資源契約共存。
  - 證據（sha256）：
    `<local-workspace>\local-repair-acceptance\verify-782f9ff-evidence\evidence\scenario-a\repair-CLIPS-shot-02.json`
    （`8d916358…`）、同目錄 `repair-CLIPS-shot-02-stages.json`（`cbd3075e…`）、
    `scenario-a-summary.json`（`3425047d…`）。

