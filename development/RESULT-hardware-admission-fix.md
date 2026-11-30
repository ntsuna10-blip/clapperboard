# RESULT-hardware-admission-fix｜G13 資源宣告、插件 preflight 與正式 manifest refresh

- 日期：2026-11-30（Asia/Taipei）
- 基準：`b500a62`（`<internal-branch>`，FINAL-ACCEPTANCE-MATRIX G13：declaration／cold-start 未收斂）
- 實作 commit：`ffbcb3f`（code／manifests／tests；`<internal-branch>`，parent `8f74b45`）；
  本文件為接續的 docs commit（docs-only，未改程式）
- 工作樹：`<integrated-worktree>`。實作期間同一工作樹有另一位工作者的
  local-repair 變更（`production/auto_producer.py`、`tools/new_work_production.py` 大量 hunk、
  `tests/test_local_repair.py`）；依 AGENTS「涉及其他作者時使用隔離 worktree」先在 linked worktree
  `<local-workspace>\worktrees\hw-admission-g13`（b500a62 起）完成／驗證，待對方 commit（`782f9ff`）後
  才把本切片 commit 到 host 分支（commit diff 只含本切片 18 檔，未夾帶對方變更）。
  隔離 worktree 的等價備份 commit：`d28fd7e`＋`75c6d19`（branch `<internal-branch>`）。
- 範圍：G13 的宣告契約、啟動前資源 preflight／admission、正式插件 registry 的 manifest refresh、測試與實測；
  `<data-dir>` 只寫入 4 個插件的 manifest（authorized formal plugin refresh），其餘正式資料零寫入。
- 邊界：無 release／publish、無新依賴、無 OOM 注入、無功耗量測；未改 delivery verdict／四軌。

## 1. 結論

G13 的宣告落差與「無 preflight 就啟動插件」已修：

1. **宣告校正**：`voice.voxcpm2` 由 `requires.vram_gib=4` 改為 8（實測增量 5,883 MiB＝5.74 GiB、
   峰值整卡 6,439 MiB，向上取整留 headroom），並宣告 `resources.max_mem_mb=12288`（實測峰值工作集
   10,643 MiB）；npr／blender／asr 首次有資源宣告（0／1／0 GiB VRAM、512／1024／1024 MiB 主機記憶體）。
2. **量測下限保護**：effective contract 取 `max(declared, measured)`。舊 manifest 宣告 4 GiB 仍會以
   實測 8 GiB 做 admission，不會因宣告過期而低估（測試固定「6 GiB free 時 4 GiB 宣告會過、實測下限不會過」）。
3. **preflight／admission**：`plugin_registry.run` 在啟動 isolated host 前，對已宣告契約的插件以
   即時 free VRAM 與 1 GiB reserve 檢查；不足即 fail closed（不啟動 adapter，dispatch 記 plugin_error 並回 core）。
   無宣告的舊插件：已知引擎用實測預設，未知插件在正式 new-work gate fail closed 並附具體原因；一般 `run`
   保持相容（advisory，不誤殺舊第三方 adapter）。引擎自身的 `offload_to_cpu` 不是豁免（ACE-Step 在該模式
   自跳 preflight 的教訓），CPU／offload 路徑改檢查主機 RAM。
4. **仲裁不再低估**：`plugin_entries`／`/api/plugins` 的 hardware 由 0 改為宣告／實測下限
   （voice 8 GiB／12 GiB、blender 1 GiB、npr／asr 0），plugin_recommend 讀到的 `requires` 也是有效下限。
5. **正式 registry refresh**：voice 1.1.1、npr 1.2.0、blender 0.4.0、asr 1.0.0 以既有 `update_plugin`
   路徑換上具資源宣告（voice 另含 48000/mono/WAV output 契約）的 manifest；版本與 previous 不動、
   可執行檔位元逐一相同（manifest-only refresh）。voice 的 1.1.0 仍可 rollback（實測 drill 通過）。
   `voice.voxcpm2-cpu` 未進正式 registry，P0 identity 三個 stage 皆 `matches_expected=true`；
   即使把它裝進複本，同 priority 下 stage table 的 P0 插件仍勝出（只有明確 priority／lock 才能覆寫）。
6. **S1 gate 看到宣告契約**：以正式 installed voice manifest 跑 `output_sanity.evaluate_voice_prep`，
   `manifest.output_contract=present`、declared 48000／48000／mono／wav、`ok=true`、hard failures 0。
7. **實測**：`nvidia-smi` total 12,227 MiB／free 11,382 MiB；voice 決策需 8,192 MiB＋1,024 reserve
   → proceed（舊宣告只會要求 4+1 GiB）；真實 npr 96 幀插件任務在 admission 後經 isolated host 完成
   （0.486 s、shot-1.mp4 sha256 `89c1a63e…`、43,315 bytes）。

殘留：無 OOM／功耗／PCIe／swap 實測；voice 只有 live reading 的 admission 決策，未重跑 35 s GPU 語音；
冷啟成本（voice 27–28 s／行、ACE-Step ~30 s）不在本切片；ACE-Step 是本 repo 外的引擎，本切片提供的是
核心層規則與測試，未改其上游程式。

## 2. 變更（commit `ffbcb3f`）

### 2.1 production/plugin_resources.py（新增，317 行）

- `MEASURED`：本次本機 probes 的實測上限表（voice／npr／blender／asr），每筆含 `vram_gib`、
  `max_mem_mb`、原始 `measured` 數值與 evidence 字串。數值是「向上取整的上限」，不是把 probe 數字
  重述成假精度。
- `declared(manifest)`：讀 `requires.vram_gib`／`resources.max_mem_mb`（不做預設）。
- `requirement(plugin_id, manifest)`：effective contract＝`max(declared, measured)`；
  `source`＝manifest／measured-default／missing；`under_declared`／`floor_applied` 標記宣告低於實測。
- `preflight(...)`：純函式決策。依序 (1) missing declaration→`RESOURCE_DECLARATION_MISSING`；
  (2) GPU 路徑 free VRAM ≥ 需求＋reserve，meter 不可讀→`VRAM_UNREADABLE`（除非 allow_unmeasured）；
  (3) RAM：有 reading 才強制，CPU／offload 且無 RAM reading→`RAM_UNREADABLE`；
  (4) `offload_to_cpu` 只記錄 `offload_is_not_a_waiver=true`，不跳過 VRAM 檢查。
  決策含 `reading`（實測值）、`needed_mib`、contract 與 evidence。
- `capacity_decision(contract, hardware)`：安裝／更新時的容量檢查（probe 不可用→
  `HARDWARE_UNVERIFIABLE`，容量不足→`VRAM_CAPACITY`／`RAM_CAPACITY`）。
- `catalog_hardware(plugin_id, manifest)`：capability catalog 用的 hardware floor（不再 0）。

### 2.2 production/plugin_registry.py（+137 行）

- `validate_manifest`：驗證 `requires{kind}`——物件、只允許 `vram_gib`、有限非負數（bool／NaN 拒絕）。
  舊 manifest 沒有 `requires` 完全不受影響。
- `_admit_invocation`（run 前呼叫）：已宣告契約的插件才做即時 free-VRAM 檢查（CPU device 走 CPU 路徑）；
  未宣告插件沿用相容路徑，advisory 不 fail；正式 production 的 fail-closed 在 new-work gate。
- `preflight(data_dir, plugin_id, ...)`：唯讀公開入口，回 ls5-plugin-resource-preflight/1，
  供 caller／驗收探針看決策與實測值，不啟動插件。
- `list_plugins` additive 加 `requires`（有效下限）、`resources`（宣告）、`resource_contract`（完整證據）。
- `plugin_entries`：`hardware` 改用 `catalog_hardware`（manifest／measured-default／minimal），
  舊的 `{"vram_gib": 0}` placeholder 移除，推薦／adaptive fit 不再低估。
- `_check_requirements`：改用同一份 contract＋`capacity_decision`（宣告低於實測時仍以實測檢查）。

### 2.3 production/capability_catalog.py（+22 行）

- `resolve_capability`：stage table 指名 P0 identity 時，在「同 locked／同 priority」的 tie 上讓
  expected plugin 先於 plugin-id 排序（明確 priority／lock 仍可覆寫）；reason 明寫
  「P0 identity plugin … wins the tie」。避免 model-config-only 變體因 id 排序意外接管 formal identity。

### 2.4 production/queue_voice.py（+7 行）

- 語音租約的 `requested_mib` 由硬寫 8192 改為 `plugin_resources.requirement("voice.voxcpm2", {})`，
  與宣告／實測下限同一來源。

### 2.5 tools/new_work_production.py（+25 行）

- `plugin_evidence`：required stage 選中的插件必須有宣告或實測預設；否則記
  `RESOURCE_DECLARATION_MISSING` 並 fail closed（`require_plugins` 的訊息帶 expected／selected 與原因）。
- `require_plugins` 失敗訊息由只有 plugin id 改為含 selected 與具體 error。

### 2.6 插件 staging manifests（plugins-work）

| 插件 | before | after |
|---|---|---|
| voice.voxcpm2 1.1.1 | `requires.vram_gib: 4`，無 max_mem | `8`＋`max_mem_mb: 12288`＋既有 output 契約 |
| voice.voxcpm2-cpu 1.1.1 | 同上 | 與 voice 相同（共用 adapter／最壞 cuda 路徑；不得被視為較省 VRAM 的第二 provider） |
| npr.illustration 1.2.0（新 staging） | 無 requires／max_mem | `vram_gib: 0`、`max_mem_mb: 512` |
| blender.npr-scene 0.4.0 | 無 requires／max_mem | `vram_gib: 1`、`max_mem_mb: 1024` |
| asr.faster-whisper 1.0.0（新 staging） | 無 requires／max_mem | `vram_gib: 0`、`max_mem_mb: 1024` |

### 2.7 測試

- 新增 `tests/test_plugin_resources.py`（32 案）：宣告驗證與舊 manifest 相容、未宣告／非法宣告、
  measured floor 壓過 under-declaration（G13 +47% 情境）、measured-default、missing declaration、
  under／over commitment、VRAM／RAM unreadable、CPU 路徑、**offload preflight 不豁免**、
  run 前 fail closed（host 未被啟動）／舊插件仍可跑、same-version refresh＋rollback、
  catalog hardware 不再 0、formal gate measured／missing／declared 三態、
  variant 不搶 P0 identity 但明確 priority 可覆寫。
- `tests/test_new_work_production.py`：fixture helper 支援 `requires`；voice.alt 替代候選宣告
  CPU 資源下限，斷言 evidence 的 `resources.source=manifest`。

## 3. 正式 registry 狀態（before／after）

方法：`plugin_registry.update_plugin(<data-dir>, source=<refresh package>)`。refresh package 由
「正式已安裝版本的檔案位元」＋「staging manifest（LF）」組成，因此是 manifest-only refresh；
evidence 內 `refresh-packages/provenance.json` 對每個檔案記錄 package／installed sha。

| 項目 | before | after |
|---|---|---|
| `plugins/state.json` sha256 | `8337fdb1be13a603…`（rev 60） | `41d7d618453fda85…`（rev 68） |
| voice.voxcpm2 | 1.1.1（previous 1.1.0）、vram 4、無 output | 1.1.1（previous 1.1.0）、vram 8／12288、output present |
| npr.illustration | 1.2.0（previous 1.1.0）、無宣告 | 1.2.0（previous 1.1.0）、vram 0／512 |
| blender.npr-scene | 0.4.0（previous 0.3.0）、無宣告 | 0.4.0（previous 0.3.0）、vram 1／1024 |
| asr.faster-whisper | 1.0.0、無宣告 | 1.0.0、vram 0／1024 |
| 可執行檔位元 | — | adapter／worker／picture／scene／motion 全部 identical（逐檔 sha） |
| P0 identity（AUDIO_PREP／KEYFRAMES／CLIPS） | true／true／true | true／true／true |
| voice.voxcpm2-cpu 已安裝 | false | false |

- `GET /api/plugins`（實例：真 StudioServer，`--api-only`，port 18791／18792，資料根為正式 registry 的
  byte copy，不動正式 receipts DB）：before → voice `output_contract_present=false`、declared 4；
  after → voice output=true、declared 8／12288；npr／blender／asr 由 measured-default 變 manifest。
- **S1 gate**（正式 installed voice manifest＋48 kHz 合成 fixture）：`ok=true`、`status=pass`、
  `manifest.output_contract=present`、declared `{sample_rate:[48000], rate:[48000], channels:[1], format:["wav"]}`、
  hard failures 空。
- **Rollback drill**（正式 registry 的 copy）：rollback voice → 1.1.0（requires 4、無 output）；
  `update_plugin` 回 1.1.1（requires 8、output present）。正式 registry 保持 1.1.1；
  before 全量檔案備份在 `formal-backup/`（含 state.json）。
- **Variant identity drill**（正式 registry copy＋安裝 voice.voxcpm2-cpu，同 priority）：
  `discover(AUDIO_PREP)` → selected `voice.voxcpm2`、`matches_expected=true`、fallback chain
  `[voice.voxcpm2, voice.voxcpm2-cpu]`；把變體 priority 設 1 → selected `voice.voxcpm2-cpu`、
  `matches_expected=false`（明確使用者設定可覆寫，但預設不影響 formal P0 identity）。

## 4. 實測（real probe，無 OOM 注入）

- GPU reading（`nvidia-smi --id=0 --query-gpu=memory.total,memory.free`）：**total 12,227 MiB／free 11,382 MiB**。
- `plugin_registry.preflight` 決策（正式 registry copy）：
  - voice.voxcpm2：needed 8,192 MiB＋1,024 reserve＝9,216；free 11,382 → proceed（contract source=manifest）。
  - blender.npr-scene：needed 1,024＋1,024＝2,048 → proceed。
  - npr.illustration：CPU，needed 0 → proceed（不再量整卡）。
  - 同一 reading 下舊 4 GiB 宣告只會要求 4,096＋1,024＝5,120 MiB；有效實測下限要求 9,216 →
    6,000 MiB free 時舊宣告會過、新契約不會（測試固定此情境）。
- 真實插件任務：`plugin_registry.run(<formal registry copy>, "npr.illustration", {96 幀})` 經
  isolated host＋admission → `ok=true`、0.486 s、輸出 `shot-1.mp4` sha256
  `89c1a63e6afccfa29e00566b64a337aa8489c9a7ad51a6a266ea915b2f17f45c`、43,315 bytes、96 frames。

## 5. 測試結果（隔離 worktree，venv CPython 3.14.10）

| 集合 | 結果 |
|---|---|
| `tests/test_plugin_resources.py` | **32 passed** |
| 插件／能力／new-work 回歸：registry、deploy、deps_deploy、authoring_packs、manifest_output_contract、run、dispatch、stage_contract、capability_identity、capability_discovery、plugin_effectiveness、plugin_centre、new_work_production | **208 passed** |
| 周邊回歸：output_sanity_gate、voice_rate_fix、voice_determinism、gpu_guard、host_admission、adaptive_deploy、plugin_compat、install_tx、control_modes（含 API）、recommend、reliability_focused、host、host_caps、combo、cloud_media、agent_cli、engine_comfyui、local_assistant、plugin_deps | **208 passed** |
| `ruff check`（7 個程式／測試檔） | All checks passed |

## 6. 證據（本機）

`<local-workspace>\hw-admission-20261130\`：

- `run_formal_refresh.py`、`run.log`、`summary.json`
- `formal-refresh-before.json`（state sha／rev 60、舊宣告、refresh package provenance、P0 identity）
- `formal-refresh-after.json`（state sha／rev 68、新宣告、逐檔 code identity、P0 identity）
- `s1-gate.json`（正式 installed voice manifest → gate present／pass）
- `rollback-drill.json`、`variant-identity.json`
- `real-plugin-probe.json`（GPU reading、逐插件決策、真實 npr 任務與輸出 sha）
- `before-api.json`／`after-api.json`、`api-before/`、`api-after/`（byte-copy data＋Studio logs）
- `formal-backup/`（refresh 前完整 plugins 樹＋state.json）
- `refresh-packages/`（manifest-only refresh package＋provenance）
- 量測來源：`<local-workspace>\probes\hw-adaptive-20261130\results\`

## 7. 殘留（明確）

1. **無 OOM／功耗／溫度／PCIe／swap 實測**：admission 是宣告＋實測上限的 preflight，未注入 OOM 驗證
   超賣後的行為；G13 的量測口徑缺口仍在。
2. voice 只有 live reading 的 admission **決策**（9,216 MiB vs 11,382 free），未為了本切片重跑
   35 s GPU 語音；真實任務用的是 CPU npr（0.5 s）。重跑 voice 不改變決策證據。
3. 冷啟成本未改：voice 每行重載 27–28 s（take2 AUDIO_PREP 134.2 s／job 150.1 s）、ACE-Step 冷啟 ~30 s；
   G13 的 cold-start 策略仍待後續切片。
4. ACE-Step 在 repo 外（`<models-dir>\ACE-Step-1.5` 的 venv）；其 `offload_to_cpu=True` 自跳
   VRAM pre-flight 的行為沒有在本切片修改，本切片只確保**核心層**不以 offload 為豁免（測試固定）。
5. npr／blender／asr 是同版本 manifest refresh（版本與 previous 不變）；registry rollback 對 voice 有效
   （1.1.0），其餘三個版本的「回滾」是 `formal-backup` 檔案還原，不是 registry 的 previous 切換；
   asr 原本就沒有 previous。
6. runtime RAM admission 在 `plugin_registry.run` 只做 advisory（不主動量主機 RAM）；strict RAM 檢查
   在 `plugin_registry.preflight`／CPU-offload 路徑。全域 RAM 壓力仍由 host admission 守門。
7. 實作期間共用 worktree 有另一位工作者的未提交變更，故先在 isolated worktree 開發／驗證；對方 commit
   `782f9ff` 後本切片已 commit 到 `<internal-branch>`（`ffbcb3f`）。隔離 worktree 保留等價
   備份 commit（`d28fd7e`／`75c6d19`），不影響整合。
8. `/api/plugins` HTTP 驗證跑在正式 registry 的 byte copy（避免開正式 receipts DB 造成 side effect）；
   正式 registry 本身以唯讀 `plugin_registry.list_plugins` 驗證，兩者 manifest 一致。
9. 量測為整卡 `nvidia-smi` used（0.3–0.4 s 取樣）與程序工作集，非 per-process VRAM 帳；宣告值為
   向上取整上限。
