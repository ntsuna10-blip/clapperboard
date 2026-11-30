# RESULT-plugin-effectiveness｜P3 效益歸因鏈 v1（installed→loaded→invoked→effective）

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：<integrated-worktree>
- 基線：af4cf49（P1 catalog、S1 gate、S2 scheduled verdict、P2 discovery 已落地）。開始本切片前另一工作者把 S2 結果文件併為 08cf039（只加 RESULT-scheduled-voice-verdict.md）；本切片提交在 08cf039 之上。
- 範圍：development/PLUGIN-ECOSYSTEM-RECONCILIATION.md §4 P3；與 development/CORE-AUTONOMY-RECONCILIATION.md S3 第 3 點（plugin_use 四態）／S4（品質證據歸因）合流，只做一份 ledger。
- 性質：加性證據帳本。重用既有 plugin_registry／plugin_dispatch／capability discovery（P2）／creative A/B；不新增 DB、表、管理層、推薦引擎或第二個 A/B。正式資料零寫入。
- 邊界：無正式資料寫入、無 release／publish、無 UI 重設計、無新依賴；未改 tools/scheduled_production.py、delivery verdict、quality schema、four_track 判定。

## 1. 結論

每次正式 new-work 執行現在留下可追溯的插件效果帳本 ls5-plugin-effectiveness-v1：逐 stage 記錄 selected plugin/version、P2 的 considered／skipped、實際 fallback_used、invoked、invocation_count、outcome、effective／ineffective／unknown 與證據 sha256；逐 plugin 另外分開 installed／loaded／invoked 三個生命週期事實（loaded＝isolated host 真的啟動過 adapter，與 invoked＝dispatch 曾呼叫不同）。帳本同時寫進 receipt.plugin_effects 與 evidence/plugin-effects.json（後者供唯讀工具／UI 讀）。

effective 只在證據存在時出現，basis 只有兩種：

1. creative-ab：同 timeline、同 plugin、有／無 creative card 的受控 A/B；輸出 sha256 不同或 mean-RGB 差 > 1.0 才算 effective（ineffective＝未偵測到改變）。判定函式只有一個 plugin_effects.creative_effect，new_work 的 receipt verdict 與 ledger 都呼叫它，不會各自漂移。
2. fallback-free-success：宣告的 production 調用完成且無回退（用於沒有 A/B 的 stage，例如 voice）。causality 明確標成 invocation-only，不是輸出改善或品質提升。

其餘一律 unknown 並附具體原因：未安裝、未載入、未調用、調用失敗、A/B 沒跑成、或像本機 ASR 這種只有量測、沒有輸出反事實的 measurement-only 插件。

真實證據（既有 take2 收據與本切片新跑的一次真插件 take）都得到三個 required 插件 effective：npr.illustration／blender.npr-scene 由 creative A/B 實測，voice.voxcpm2 由無回退調用＋voice sanity 證據；ASR 有被調用但 effect 保持 unknown。Studio /api/plugins 可用既有 run 證據唯讀顯示 last_outcome／effect，無證據就回 unknown；plugin state 位元不變。

## 2. 變更

### 2.1 production/plugin_effects.py（新增，純讀／純組裝）

- SCHEMA = ls5-plugin-effectiveness-v1；EVIDENCE_RELATIVE = evidence/plugin-effects.json。
- creative_effect(sha256_differ, rgb_max_delta)：唯一的 A/B 判定（門檻 1.0）；creative_ab_effect(row) 產生 state／basis／reason／causality＋證據 sha。
- build_ledger(plugin_info, stages, capability_resolution, creative_ab, quality, run)：由既有證據組 ledger。stage→expected plugin 直接用 capability_catalog.STAGE_CAPABILITIES（P1 單一身分表），不新增第二張表。
- 逐 stage：selected（plugin+version）、considered／skipped（P2）、fallback_used（dispatch 實際轉折：from／to／failure／reason／attempt）、invoked、invocation_count、outcome、effect（含 evidence 清單；ref 為 receipt 相對路徑，sha256 是證據 payload 的正規化 sha）。
- 逐 plugin：installed（registry state）、loaded（host 真的啟動過：production 成功、A/B probe 成功，或失敗類別不是 spawn_error／plugin_error）、invoked（dispatch 曾呼叫）、invocation_count（正式 production 成功調用；voice 為逐句 line 數，KEYFRAMES／CLIPS 為 1）、evidence_invocation_count（A/B probe 調用，2 次＝有／無卡）、outcome、fallback_used、stages、effects_by_stage、effect。
- 被 skipped 的候選（例如停用的同 capability 插件）也進 plugins 並記 resolution-skip 證據與原因；fallback 失敗的候選記 dispatch-failure 證據、loaded=false（未送達）或 true（已啟動但失敗），effect unknown。
- 可選插件（optional_plugins）：目前唯一調用點是 output-sanity 的 ASR 辨識；列為 invoked、loaded，但 effect 一律 unknown（有 quality-measurement 證據 sha，不宣稱輸出效果）。
- ledger_from_receipt(receipt)：舊收據（含 take2）在沒有 plugin_effects 時可即時推導同一 schema；無 dispatch_evidence 時 invocation_count 回退到舊欄位（voice lines），無 capability_resolution 時 considered／skipped 留空並記 resolution_note，不補寫舊收據。
- load_run_ledger(run_dir)：唯讀讀 evidence/plugin-effects.json，否則退回 receipt.json 推導；找不到就回 (None, source.reason)。
- attach_plugin_effects(rows, ledger, source)：把 effect 加進 /api/plugins 的 row，並回 payload summary；unknown 一定帶具體 reason。

### 2.2 production/plugin_dispatch.py（輸出加性欄位）

- 成功 plugin 分支的 outcome 增加三鍵：loaded=True、elapsed_s（本次 dispatch 牆鐘）、settings_sha256（registry.resolve_settings 的 effective 設定正規化 sha）——讓 ledger 能指向「這次調用實際用了哪組設定」。
- 失敗路徑與 core fallback 增加 loaded：spawn_error／plugin_error（請求從未送達）為 false，timeout／nonzero_exit／protocol_error／oversized_response（可能已啟動）為 true；「完全沒有 plugin」的既有三分支 dict 形狀完全不變。
- record_outcome 的 last_outcome 同步加 loaded（狀態 schema 不變、不新增表）；重試與跨候選回退政策（P2）完全不變。

### 2.3 tools/new_work_production.py

- creative_card_ab 的 effective／verdict 改呼叫 plugin_effects.creative_effect；A/B 執行方式、receipt 欄位形狀與 four_track 判定不變（同一判定來源，非新實作）。
- AUDIO_PREP 記錄 invocations=len(lines)、dispatch_evidence（loaded／elapsed_s 合計／settings_sha256／fallback_used）與 optional_plugins（ASR 有實際辨識時記 plugin id/version/invocations/role；recognition skipped 時不記）。voice_tts 同步加同樣的加性欄位。
- KEYFRAMES／CLIPS 的 stage record 加 invocations=1（一次 stage 一次 plugin 調用）。
- run_pipeline 在既有 quality／four_track 之後組 ledger：receipt.plugin_effects = build_ledger(...)，並寫 evidence/plugin-effects.json。delivery verdict、quality schema、four_track、既有 top-level 欄位均未改。

### 2.4 production/plugin_registry.py

- list_plugins row 加 last_outcome（既有 record_outcome 的唯讀呈現，additive）。
- record_outcome 文件註明 outcome 可帶 effect 形狀的加性欄位；state schema STATE_SCHEMA 不變，仍是最後一筆、不新增表。

### 2.5 Studio／插件中心（唯讀）

- GET /api/plugins 支援可選 run_dir 查詢參數：用 load_run_ledger 讀該 run 的既有證據（優先 evidence/plugin-effects.json，否則 receipt.json），row 加 effect，payload 加 effects（schema、source.run_dir／evidence／sha256、known／unknown、rules、stages）。沒有 run_dir 或找不到證據時每個插件 effect 都是 unknown 並附 reason；不回 422、不猜測。
- row 另加 last_outcome（來自 plugin state，若曾有 dispatch 記錄）。既有 schema 代號 ls5-plugins/1、plugins 陣列與所有舊欄位不變（additive only），本 API 不寫 plugin state。
- web/plugins.js：既有插件卡片多一行效果提示（有效／A/B 未偵測到改變）或最近執行成功／失敗；unknown 不渲染，不做 UI 重設計。

## 3. 契約（加性）

    receipt.plugin_effects = {
      "schema": "ls5-plugin-effectiveness-v1",
      "generated_at": "...",
      "run": {"job_status": "COMPLETED", "completed": true, "blocked_stage": null},
      "rules": {"effective_only_with_evidence": true, "bases": {...}, "causality": "...", "not_a_ranking": "..."},
      "summary": {"stages": 3, "plugins": 4, "effective": [...], "ineffective": [...], "unknown": [...],
                  "fallback_stages": [...], "optional_invoked": [...]},
      "stages": {"AUDIO_PREP": {...}, "KEYFRAMES": {...}, "CLIPS": {...}},
      "plugins": {"voice.voxcpm2": {...}, ...},
      "optional": [...]
    }

stage／plugin 的 effect 一律是 {state: effective|ineffective|unknown, basis: creative-ab|fallback-free-success|none, reason, causality: measured-output-delta|invocation-only|none, evidence: [{kind, ref, sha256, detail}]}。舊收據沒有 plugin_effects 也可用 ledger_from_receipt 得到同 schema，read-only。

## 4. 測試與驗收（本工作樹實測）

全部以 python 執行；臨時目錄在 .pytest-tmp（不進 commit）。

| 集合 | 結果 |
|---|---|
| 新增 tests/test_plugin_effectiveness.py（四態、loaded≠invoked、skipped／fallback 原因、無證據 unknown、A/B 單一判定、舊收據推導、receipt 加性、API shape／唯讀） | 9 passed（7.36s） |
| 迴歸：test_new_work_production（34）＋ P1/P2 插件契約／dispatch／registry／host／run／compat／combo／deploy／stage contract／capability identity／discovery／frontend API contract（15 檔）＋ auto_producer 三檔 | 251 passed（90.43s） |
| test_ui_defects.py -k plugin（插件中心 UI） | 3 passed（5.27s） |
| ruff check（本切片 6 個 Python 檔＋新測試） | All checks passed |

測試直接驗證：installed=true 但未調用時 loaded／invoked=false、effect unknown；spawn_error（未送達）loaded=false 而 timeout（可能已啟動）loaded=true；fallback 場景 failed 候選有具體 failure／reason 且不宣稱 effect，實際完成者才有 effective；receipt 推導與執行時 ledger 完全一致；delivery verdict 與 four_track 未變；/api/plugins 讀取前後 plugin state sha256 相同。

## 5. 真實證據

### 5.1 既有 take2 收據（不重跑，驗證向後相容推導）

來源：<voice-workdir>-music-final\take2（receipt.json sha256 = 2f931e2320e76186c5e784918d72931ffa24dd675b7075c11ebfe9f28bf234af；舊收據沒有 dispatch_evidence／capability_resolution／plugin_effects）。本機證據：<local-workspace>\p3-plugin-effectiveness\take2-ledger.json。

| stage | selected | invocations | effect／basis | evidence sha256 |
|---|---|---|---|---|
| AUDIO_PREP | voice.voxcpm2@1.1.1 | 4 | effective／fallback-free-success | 11316e15ad23cfda06fef1b24d96c776a661fd650e64e50d2bf3b04aaf28e914 |
| KEYFRAMES | npr.illustration@1.2.0 | 1 | effective／creative-ab | d69ff0fd65a094006614de11580375664484c3e2244b995e5a21de8ef1e2ef92 |
| CLIPS | blender.npr-scene@0.4.0 | 1 | effective／creative-ab | de7e3b56477745fd3dc2f282ba6387a1bd52cba4cbbac8aaea55238c4edc2483 |

ledger summary：effective = blender.npr-scene、npr.illustration、voice.voxcpm2；unknown = 0（required 範圍）；npr／blender 各有 evidence_invocation_count=2（A/B 兩臂），voice=0。loaded 由成功的 stage 記錄推導，invocation_count 由舊 lines 欄位回退。take2 當時 ASR 未被調用，因此 optional_invoked 為空（不會把已安裝誤報成已生效）。

### 5.2 新跑一次真插件 take（最終程式碼）

路徑：<local-workspace>\p3-plugin-effectiveness\fresh-take；job nw-20261130-034140-7c5d99；ok=true、COMPLETED、master sha256 db219fc394a14e06b04acf9babaf6c920c3afe7424a9f34875c22e980b195008、delivery_verdict ok=true、creative_ab KEYFRAMES／CLIPS 都 effective。plugin registry 由 <data-dir>/plugins 唯讀複製（source／copied state sha256 都是 9238c9dab2141ca25511f200f4746f134907b629e26d778102e4ec52b9349922，state revision 48），正式資料根未被寫入。本機證據：fresh-take-ledger.json、evidence/plugin-effects.json。

| stage | selected／actual | invocations | effect／basis | evidence sha256 |
|---|---|---|---|---|
| AUDIO_PREP | voice.voxcpm2@1.1.1 | 4 | effective／fallback-free-success（invocation-only） | 1ca70421707617e29006b89a7ada07e57b7c6e96d95b718fa309aced998bfa0b＋quality fb49a4eb6116a8606630d43e8512cb9fadb4322ab693f96c664f6b4337192899 |
| KEYFRAMES | npr.illustration@1.2.0 | 1 | effective／creative-ab（sha256_differ=true、RGB delta 4.8／7.0） | d69ff0fd65a094006614de11580375664484c3e2244b995e5a21de8ef1e2ef92 |
| CLIPS | blender.npr-scene@0.4.0 | 1 | effective／creative-ab（sha256_differ=true、RGB delta 4.94／9.98） | 7a2211f5297cf4298679efd05abbf639cba3577c7eedead697aa10de32492966 |

- 逐 plugin：voice／npr／blender 都 installed=true、loaded=true、invoked=true、outcome=ok；voice invocation_count=4、npr／blender=1 且 evidence_invocation_count=2。summary：effective 三個 required；unknown 只有 asr.faster-whisper。
- optional plugin：asr.faster-whisper@1.0.0 被 AUDIO_PREP 的 recognition gate 調用 4 次（loaded／invoked=true，recognition status=passed、mean 0.746、max 1.0），ledger 記 evidence sha 88047c58b2de5cc9ae1a6adc2fd8fe364955fe4c1e21b906c2551ece761a704f，但 effect 保持 unknown（只有量測、無輸出反事實）。
- 用 receipt 重新推導的 ledger 與即時寫入完全一致（derived_equals_live=true），證明 receipt 是自足證據、不是寫死的 UI 資料。

### 5.3 Studio／diagnostics 唯讀讀取（take2）

以 take2 的 plugin registry 複本啟動隔離 Studio，GET /api/plugins?run_dir=<take2>：known=3、unknown=6（其餘已安裝但本次證據未涵蓋的插件，例如已停用／退役／資料型插件）；三個 required 插件的 effect 與 5.1 表格一致（basis／evidence sha 相同）。不帶 run_dir 時全部 unknown，reason=no run evidence supplied to /api/plugins。讀取前後 plugin state sha256 都是 550c30f7483386f7ab3f7598c413c0db89a18351e1b8a30871b00989f6b22240（位元不變）。本機證據：take2-api-evidence.json。

## 6. 無假因果（no false causality）

- creative-ab 只證明「creative card 讓輸出不同」（sha／mean-RGB delta），不證明「更好」；ledger 的 causality 寫 measured-output-delta，不寫品質提升。完全沒有卡片的變體也可能更好。
- fallback-free-success 只證明宣告調用完成且無回退，不代表輸出改善；ledger 明寫 invocation evidence only、causality=invocation-only。voice 沒有 A/B 反事實，因此不宣稱品質。
- ineffective＝在這次 A/B 沒偵測到改變，不是「有害」或「無用」。
- measurement-only 插件（ASR）即使辨識通過也保持 unknown：有量測證據，但沒有輸出反事實，不宣稱插件讓成片變好。
- ledger 不跨 run 聚合、不做排行、不自動晉升或淘汰；summary 只是本次 run 的計數。

## 7. 殘留與不在範圍

- 舊收據（take2 等）沒有 dispatch_evidence／capability_resolution：loaded 由成功 stage 推導、considered／skipped 空缺並有 resolution_note；不回寫舊收據、不補造歷史證據。
- optional plugin 接線目前只涵蓋 output-sanity 的 ASR；其他 optional 調用點要在自己的調用處記 optional_plugins 才會進 ledger。
- 尚未做跨 run 聚合／趨勢／插件淘汰建議（刻意，屬後續切片）。
- /api/plugins 的 run_dir 由呼叫端指定；沒有新增「最近一次正式 run」指標檔（避免新管理層）。P5 的完整插件中心證據面（相容性、used_in 等）不在本切片。
- 未做正式資料寫入、release、publish；<local-workspace>/p3-plugin-effectiveness 與 .pytest-tmp 是本機證據／暫存，不進 commit。

## 8. 重現

    python -m pytest tests\test_plugin_effectiveness.py -q
    python -m pytest tests\test_plugin_effectiveness.py tests\test_new_work_production.py tests\test_plugin_dispatch.py tests\test_plugin_registry.py tests\test_plugin_run.py tests\test_plugin_host.py tests\test_plugin_control_modes.py tests\test_plugin_control_modes_api.py tests\test_plugin_compat.py tests\test_plugin_combo.py tests\test_plugin_deploy.py tests\test_stage_plugin_contract.py tests\test_capability_identity.py tests\test_capability_discovery.py tests\test_frontend_api_contract.py tests\test_auto_producer.py tests\test_auto_producer_control.py tests\test_auto_producer_safe_control.py -q
    python -m pytest tests\test_ui_defects.py -q -k plugin

本機證據腳本（不進 commit）：<local-workspace>/p3-plugin-effectiveness/run_evidence.py（take2 ledger＋Studio API 唯讀）、summarise_take.py（fresh-take ledger 摘要）。
