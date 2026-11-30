# RESULT-capability-discovery-v1｜P2 確定性插件用途發掘 v1

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`
- 基線：`d794e72`（P1 capability catalog `ab85217` ＋ S1 output sanity gate `df5f5d3`／`97f34ce` 文件 `d794e72`）；同分支其後併入 S2 排程 verdict 收斂 `1804f47`（另一工作者，本切片不碰 `tools/scheduled_production.py`、`production/output_sanity.py`）。本切片提交在 `1804f47` 之上。
- 範圍：`development/PLUGIN-ECOSYSTEM-RECONCILIATION.md` §4 P2；與 `development/CORE-AUTONOMY-RECONCILIATION.md` S3 第 2 點（只要求 capability、不再要求 plugin id）合流。
- 性質：確定性資格發掘（非語意 LLM）；重用 `production/capability_catalog.py` 既有 resolver，不新增 DB／表／服務。
- 邊界：沒有正式資料寫入、沒有 release build／publish、沒有 UI 重設計、沒有新依賴；未改 delivery verdict 與 voice sanity gate；未改排程母帶與 S2 檔案。

## 1. 結論

核心現在能在一個 stage／role 上取得**有序候選鏈**，而不是只問「這個 stage 的唯一 capability」：`production/capability_catalog.discover` 以 P1 resolver 逐 capability 解析，回傳 `ls5-capability-discovery-v1` 決策（requested／considered／skipped 原因／selected＋reason／fallback_chain），順序沿用既有 registry 契約（使用者鎖定優先 → 設定 priority → plugin id 決定性 tie-break）。`plugin_registry.discover` 是同一邏輯的唯讀入口，`select_plugin` 回傳相同第一候選（P0 行為不變）。

候選回退已變成真的：`plugin_dispatch` 在**請求尚未送達**的失敗（plugin_error／spawn_error，例如選中插件在 dispatch 時已停用、版本檔缺失、非可執行）會嘗試下一個相容候選並記錄 from/to／原因／attempt；可能已執行過的失敗（timeout、nonzero_exit、protocol_error、oversized_response）仍直接回核心，避免第二個 adapter 重複付費或不可逆副作用。P0 new-work 只有一個候選時行為與版本身分完全相同；有第二個相容候選時不再於 preflight 就失敗，而是在 dispatch 回退並在收據記身分偏離。全部無候選時仍 fail closed。

每 stage 的解析決策寫入 new-work receipt（`capability_resolution`，schema `ls5-capability-resolution-v1` ＋ additive `discovery_schema: ls5-capability-discovery-v1`）、`evidence/capability-resolution.json` 與 `evidence/stages.json`／receipt 的逐 stage 記錄；delivery verdict 與 `ASSEMBLE`／`QC` 完全未動。manifest 的 `alternatives`（capability id 清單）首次有執行期用途：作為直接候選耗盡後、經同一硬性門檻解析的替補並標記宣告插件。

## 2. 變更

### 2.1 確定性選路（production/capability_catalog.py，+273 行）

- 新增 `DISCOVERY_SCHEMA = "ls5-capability-discovery-v1"`、`discover(data_dir, *, stage=, capability_ids=, role=, include_alternatives=True)`：
  - capability 來源依序為明確 capability 清單、`STAGE_CAPABILITIES` stage 表、catalog role（`capabilities_by_role`）；
  - 每個 capability 走既有 `resolve_capability`：enabled/installed、manifest kind/entry／版本目錄、`check_compatibility`（core/contracts/platform/conflicts/deps）、core_min、retired/incompatible 能力與退役 plugin 全部是硬性淘汰條件，並產生具體 skip 原因；
  - 排序沿用 `select_candidates`：locked（必須勝出）→ priority（高者先）→ plugin id（既有 reverse 排序）；
  - `manifest.alternatives` 補在直接候選之後，逐項再走同一 resolver，帶 `source: "manifest-alternatives"`、`declared_by`；retired alternative 直接淘汰並記原因；
  - 回傳 `selected`（含 capability／plugin／version／priority／locked／mode／status／source／reason）、`fallback_chain`（dispatch 順序）、`considered`（含 eligible）、`skipped`、`retired`、`capabilities` 摘要、`alternatives`（declared／used／skipped）、`reasons`，stage 表有預期 plugin 時回 `matches_expected`（P0 身分）。
- 新增 `capability_resolution_record(discovery, *, fallback_used=None)`：收據／證據用的 `ls5-capability-resolution-v1` 記錄（capability／considered／skipped／selected＋version／fallback_chain／fallback_used／reason／reasons），additive 加 `discovery_schema`。
- `resolve_capability` 的 manifest capability 比對改走 `canonical_id`（alias 正規化），並對正規化後的宣告檢查 retired；historical id（例如 `asr.faster_whisper`）不再被誤判為「未宣告」。

### 2.2 執行期回退（production/plugin_dispatch.py）

- `dispatch(..., candidates=None)`：stage caller 傳入 discovery chain；capability caller 預設只取該 capability 的直接 eligible provider（維持 pre-P2 契約，不把任意請求送到別的 capability 插件）。
- 同 plugin 的有界重試政策不變（spawn_error 重試 1 次；timeout 只在 idempotent=true 時重試）；新增**跨候選**回退僅限 `PRE_DELIVERY_FAILURES = {plugin_error, spawn_error}`，並以 `fallback_used` 記錄 `{from,to,capability,failure,reason,attempt}`。
- 假設「可能已送達」的失敗（timeout／nonzero_exit／protocol_error／oversized_response）仍不換第二個 adapter，直接回核心一次（避免重複生成／扣款）；原單候選輸出 key 形狀保持不變（無插件時仍是嚴格三鍵 dict）。
- `LS5_CAPABILITY_FALLBACK=0|false|off|no` 可回舊單候選行為（設定旗標只影響是否嘗試下一候選；解析與記錄永遠發生）。

### 2.3 路由接線

- `production/plugin_registry.py`：新增唯讀 `discover`（委派 capability_catalog，保留 registry 對外讀入口）；`select_candidates` 改以 `canonical_id` 比對 manifest capability（alias 一致），排序與 `select_plugin` 回傳契約不變。
- `production/auto_producer.py`：新增 `_plugin_stage_discovery`；`_plugin_capable` stage 模式改用 discovery 的 selected＋fallback_chain 呼叫 dispatch，接受鏈上任一候選並記錄 `stage_plugin.discovery`／`capability_resolution`（含 `fallback_used`）；`resolver` 證據（P1）保留。可能已經執行的失敗仍依原本 `unusable_artifacts`／`plugin_failure` 回核心一次（new-work 則 fail closed）。
- `tools/new_work_production.py`：
  - `plugin_evidence`／`require_plugins` 改以 discovery 為準：每個 required stage 只要**至少一個 eligible 候選**就 `ok`，P0 預期 plugin 是否被選中改記 `matches_expected`／`identity`（證據，不是硬閘）；無任何候選仍 `PLUGIN_UNAVAILABLE` fail closed，錯誤訊息與 `unavailable` 清單保持原契約。
  - `plugin_stage_executor`：核心 fallback 仍禁止；實際 plugin 必須在該 stage 的 discovery 鏈上，否則 fail closed；stage 記錄新增 `expected_plugin`／`matches_expected`／`discovery`／`capability_resolution`／`fallback_used`。
  - AUDIO_PREP voice 路徑同樣用 discovery chain 選 plugin（seed 契約依實際 plugin 判定），記錄 `plugins_used`／`fallback_used`。
  - `run_pipeline` 在任何 stage 執行前寫 `evidence/capability-resolution.json`，receipt 加 top-level `capability_resolution`（涵蓋 AUDIO_PREP／KEYFRAMES／CLIPS）；逐 stage 記錄同步進 `evidence/stages.json` 與 receipt。delivery verdict／四軌／quality 欄位未動。

## 3. 驗收證據（本工作樹實測）

全部以本工作樹 `python -m pytest ... --basetemp .pytest-tmp\...` 執行：

| 集合 | 結果 |
|---|---|
| 新增 `tests/test_capability_discovery.py`（排序／鎖定／priority／id tie-break、disabled／retired skip、無候選 fail closed、manifest alternatives、role 發掘、P0 身分、dispatch 回退、flag、已送達失敗不換手、stage 回退記錄） | **11 passed** |
| `tests/test_new_work_production.py`（含 3 個新增：逐 stage resolution、替代候選 preflight、new-work stage 回退；既有 31 案） | **34 passed**（32.6s） |
| P1 廣域插件／能力契約（capability identity／discovery／combo／compat／control modes／deploy／deps／dispatch／host／install_tx／recommend／registry／reliability／run／stage contract／adaptive deploy／agent-cli／cloud-media／comfyui 退役／local-assistant 退役） | **244 passed**（27.4s） |
| `test_auto_producer.py`／`test_auto_producer_control.py`／`test_auto_producer_safe_control.py` | **36 passed**（45.8s） |
| `test_scheduled_production.py`（S2 檔案，回歸確認不受本切片影響） | **14 passed** |
| `test_output_sanity_gate.py`／`test_onboarding.py`／`test_encyclopedia.py` | 32／21／2 passed |
| `ruff check`（本切片 7 檔） | All checks passed |

P0 identity（測試層）：`test_p0_stage_discovery_keeps_the_required_plugin_identity` 對 AUDIO_PREP／KEYFRAMES／CLIPS 驗證 selected＝voice.voxcpm2／npr.illustration／blender.npr-scene、`matches_expected=true`、鏈首與 `select_plugin`／`resolve_stage` 一致；正式 e2e receipt 亦逐 stage 斷言相同身分與 `fallback_used=null`。

環境既有阻塞（非本切片造成）：`tests/test_adaptive_router.py::test_gpu_lock_json_pid_parsing_in_kb_and_scheduler` 會終止 pytest 程序（`production/issue_knowledge_base._pid_alive` 在 Windows 以 `os.kill(pid, 0)` 探測存活 PID，CPython／Windows 會以 TerminateProcess 結束該 PID；未改動該檔）。其餘 `test_adaptive_router` 案正常。

## 4. 真實 run 證據

證據目錄（本機，未提交）：`<local-workspace>\p2-capability-discovery\`；腳本 `run_evidence.py` 只讀正式收據根並在 `.local` 內重建工作區。

1. **正式 take2 registry 唯讀重解析**（`take2-discovery.json`；`<voice-workdir>-music-final\take2\plugins`，state revision 54、9 plugins／6 enabled）：
   - AUDIO_PREP→voice.voxcpm2 1.1.1、KEYFRAMES→npr.illustration 1.2.0、CLIPS→blender.npr-scene 0.4.0，3/3 `matches_expected=true`，fallback_chain 各 1 筆。
   - role 發掘（P2 新增）：`role=asr` → 選中已啟用但未被任何 stage 使用的 `asr.faster-whisper 1.0.0`（capability `asr.faster_whisper_local`，alias 生效）；`role=image` → requested cloud.gemini_media／gen.npr_illustration，停用的 cloud.gemini-media 以「plugin is disabled」skip、選中 npr.illustration；`role=voice`／`video` 亦解析成功。
   - retired capability `gen.comfy_flux3_image` → `selected=null`、原因「能力 … 已退役；不可安裝、選用或推薦」。
2. **回退鏈實證**（`fallback.json`；上列 take2 registry 的 `.local` 複本 ＋ 1 個合成 `demo.npr-alt` KEYFRAMES 插件）：
   - 解析鏈 `[npr.illustration 1.2.0, demo.npr-alt 1.0.0]`（同 priority 0，plugin id 決定順序）。
   - 解析後把 npr.illustration 停用，dispatch 收到原鏈：`via=plugin`、`plugin=demo.npr-alt`、`fallback_used=[{from: npr.illustration, to: demo.npr-alt, failure: plugin_error, reason: "plugin is disabled: npr.illustration"}]`、`candidate_index=1`。
   - stage 級（模擬 selected 版本檔在 dispatch 時缺失）：核心 0 次、`plugin=demo.npr-alt`、關鍵幀 2 鏡、`capability_resolution.selected.plugin=npr.illustration`、`fallback_used.reason="plugin files are missing: npr.illustration@1.2.0"`。
3. **新跑一次小型正式 new-work take**（`new-work-summary.json`／`new-work-receipt.json`／`new-work-capability-resolution.json`／`new-work-stages.json`；真 FFmpeg、真 plugin host、假 adapter 輸出）：`ok=true`、job `COMPLETED`、master `63cc6523abc98d976690f6ebb17e121b39f057be807f55226343ab751904dd08`、delivery verdict ok=true；receipt `capability_resolution.stages` 三階段齊備，selected plugin／version 與 stage 記錄一致，`fallback_used=null`；creative A/B 與本切片前一致（KEYFRAMES effective；CLIPS ineffective 仍如實記錄，未改判定）。

## 5. 殘留（後續切片）

- 跨 capability 的組合（composition）與輸出互換仍未做；本切片只做同一 stage 的 capability 候選鏈（含 manifest alternatives）。
- 回退只覆蓋「未送達」失敗；已可能執行過的失敗仍回核心／fail closed 一次（刻意如此，避免重複生成與扣費）。若要跨候選重試已送達失敗，需先有 side-effect CAS／冪等證明。
- 效能：每次 stage 選路會多讀 1 次 registry state（resolve＋discover 各一次）；正式資料量小，未做快取（不新增狀態）。
- `manifest.alternatives` 目前 shipped 插件 0 個宣告，機制由合成測試與 `.local` 證據驗證；真正使用需插件作者宣告。
- 未做正式資料寫入、release、發布；`.pytest-tmp` 與 `<local-workspace>/p2-capability-discovery` 為本機暫存證據，不進 commit。
- P3 效益歸因、P4 L0/L1 資料插件 consumer、P5 插件中心 UI 未做。
