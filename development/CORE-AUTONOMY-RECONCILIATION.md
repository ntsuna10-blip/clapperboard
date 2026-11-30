# CORE-AUTONOMY-RECONCILIATION｜核心自主智能與插件生態現況對帳（唯讀）

- 性質：最高工作單「MAXIMUM CORE INTELLIGENCE & AUTONOMOUS PLUGIN ECOSYSTEM（01–26）」第 09／10／12／15／16／17／21 節的現況對帳、缺口矩陣與最小切片提案。**本輪唯讀，不改程式、正式資料、資料庫、release 或發布。**
- 基準 worktree：`<integrated-worktree>`。受稽核指令基線 `a5a0d62`；稽核開始時 HEAD 為 `92f8ae0`（= `a5a0d62` + 僅新增 `development/MAXIMUM-CORE-INTELLIGENCE.md` 的 docs commit，程式碼與 `a5a0d62` 相同）。稽核期間並行落地的 docs-only commit `5464bc3` 新增 `RESULT-final-master.md`、`development/VOICE-MUSIC-FINAL.md`（新 valid 母帶證據）；production 程式仍未變。
- 稽核時間：2026-11-30 10:16–10:4x（Asia/Taipei）。正式資料 `<data-dir>` 僅唯讀查詢（plugins/state.json、installed manifest）；未寫入、未生成、未付費、未發布。
- 寫入邊界：唯一寫入＝本文件；其後以 docs-only commit 提交（不含程式／測試／正式資料／release）。
- 判定語言：**EXISTS**＝有實作且有效；**PARTIAL**＝有機制但範圍不足或有明確缺口；**MISSING**＝沒有可用機制。證據等級：**R**＝有近期正式產物／收據／事故可直接核對；**C**＝現役程式＋測試可重現但無近期正式事故；**S**＝只有設計風險，尚無程式或真實案例。
- 與既有稽核的關係：`<internal-docs>/RECONCILIATION-20261129.md`（b302074，P0 十能力區）、`BACKEND-AUDIT-80.md`（af2a9f0，61–80 後端深度）、`ANTI-SLOP-50.md`（81–110 母帶品質）、`ACCEPTANCE-100-v214.md`（2.1.4 dev-env 100/100）、`BUNDLED-PLUGIN-ACCEPTANCE.md`、`VOICE-FORMAL-ACCEPTANCE.md`、`FOUR-TRACK-STATUS.md` 已分別處理版本／UI／後端／母帶驗收；本文件只補最高工作單第 09／10／12／15／16／17／21 節，不重複它們的結論。

---

## 1. 結論摘要

### 1.1 章節矩陣（09／10／12／15／16／17）

| 節 | 主題 | 判定 | 一句話現況 |
|---|---|---|---|
| 09 | 自主插件用途發掘（發現→理解→情境→階段→組合→相容→隔離驗證→效益→正式使用） | **MISSING** | 只有「manifest 宣告 capability → 固定 stage→capability→plugin id 映射」；沒有用途推導、內容情境匹配、跨插件組合或使用效益驗證。已安裝且 enabled 的 `asr.faster-whisper`、`content.ls5-core` 完全沒有被產線使用。 |
| 10 | 選擇與深度控制（何時／為何／哪個功能／如何組合／參數／資源／驗收／校正釋放） | **PARTIAL** | 有 capability 選擇、priority/鎖定、settings schema 驗證、timeout、GPU lock；但沒有內容導向的選擇理由、跨插件組合、資源規劃與「釋放校正」決策。多個 adapter 宣告的 settings 實際不被消費。 |
| 12 | 自適應校正（觀測→診斷→候選→隔離驗證→品質比較→採納或回退，且有界） | **PARTIAL** | 有有界重試、失敗分類、L1 slot 隔離修復、artifact fence；但沒有候選間品質比較、沒有採納/回退判準、G3 一致性修復預設關閉、重試無退避。 |
| 15 | 多模態辨識／品質評估／缺陷定位／根因 | **PARTIAL** | 確定性時間定位（black/quiet/freeze 的 ms 區間、逐鏡 frames）存在；像素級跨鏡一致性存在但預設關閉；區域級工具 `shot_region_qc.py` 存在但零消費者；ASR 能力已安裝卻未進入母帶驗收；沒有「確定缺陷／可能缺陷／藝術偏好／無法判定」的分類與可信度。 |
| 16 | 精確局部修復（參數→局部→區段→鏡頭→模型替換，且只失效受影響下游） | **PARTIAL** | 有 artifact 級 lock/adopt/reject、只失效下游、L1 REGENERATE_SLOT、G3 逐鏡修復；但沒有鏡頭內時間區段／區域修復，也沒有「先參數、再局部」的升級順序；正式產線預設不啟用逐鏡修復。 |
| 17 | 效益歸因（是否真的改善品質） | **PARTIAL** | 有 creative card A/B 與 `effective` 旗標（KEYFRAMES/CLIPS），但只證明「輸出有變」，不證明「變好」；voice/ASR 沒有 A/B；交付 verdict 與 plugin 之間沒有品質歸因。 |

**統計：EXISTS 0／PARTIAL 5／MISSING 1（共 6 節）。** 最缺的是第 09 節（用途發掘）與第 15/17 節的「辨識→歸因」閉環；第 10/12/16 節屬「零件在、流程不成環」。

### 1.2 第 21 節 20 項缺口矩陣統計

**EXISTS 3（#8、#10、#20）／PARTIAL 13（#1、#3、#4、#5、#6、#7、#11、#13、#14、#15、#16、#18、#19）／MISSING 4（#2、#9、#12、#17）。**

有**真實證據（R）**的缺口共 **7 項：1、2、3、6、8、16、18**；其餘多為程式＋測試（C）或尚無案例（S），詳見 §4。

### 1.3 最重要真實缺陷（本稽核主結論）

**交付 verdict 是純技術檢查，沒有語意／可辨識性／輸出速率契約，也沒有把已安裝的 ASR 能力接進驗收；結果是一支 3 倍慢、無法辨識的母帶仍拿到 `ls5-delivery-verdict/1` 9/9 PASS。**

- 舊 plugin `voice.voxcpm2 1.0.0／1.1.0` 把 48 kHz 波形寫成 16 kHz WAV 標頭（只錯標、未重取樣）：`RESULT-voice-rate-fix.md` §1；正式母帶 `<acceptance-workdir>\final-blender3-20261130\receipt.json` 記錄 `voice=1.0.0`、TTS `rate=16000`、master `1092 frames／45.5 s`、verdict `ok=true` 9/9，freeze 區間 `[[1667,2042],…,[40000,45500]]` 也全部 PASS。
- 錯標讓對白窗膨脹約 3 倍（1.1.1 實測舊 raw 5280/10080/8160/4320 ms → 新 1760/3360/2720/1440 ms；舊 take 684 frames／28.5 s、basis=`dialogue-window`，新 take 254 frames／10.583 s、basis=`planned`）：`<voice-workdir>-determinism\takes-20261130\run1\receipt.json`、`RESULT-voice-rate-fix.md` §3/§5。
- 同一套本機 ASR 對 1.1.0 轉錄相似度 0.0／0.071／0.0／0.167，對 1.1.1 為 0.667／0.583／1.0／0.4（`RESULT-voice-rate-fix.md` §3.1）。**ASR 能力明明已安裝（`asr.faster-whisper 1.0.0` enabled），但新作產線沒有使用它做驗收**（見 §6）。
- 目前修正只在 plugin 1.1.1（commit `3a017c4`），核心沒有「輸出速率契約＋時長合理性＋可辨識性」閘門，**同類缺陷（未來的 TTS／變聲／對嘴／音樂 bed）不會被自動擋下**。
- 稽核期間並行完成的新 valid 母帶（`b03b6f51…`、10.583 s／254 frames、含系列音樂床）證明「修正後 + ASR 量測」可行：乾淨 TTS ASR 0.667／0.583／1.0／0.4，交付母帶逐 cue 0.667／0.917／0.818／0.182（`RESULT-final-master.md` §4）；但這支母帶的 ASR 是**管線外的人工驗證**，不是核心 gate。另有 `INVALIDATED.md` 列 11 支 1.0.0／1.1.0 錯標母帶作廢並保留原檔（含 `9af48e78…`、`143f42ad…`）。

這個缺陷同時是第 09（已安裝能力未被發掘使用）、15（無辨識驗收）、16（無偵測即無局部修復）、17（無品質歸因）的具體交集，故列為最高修補優先。

---

## 2. 現役架構（實際呼叫鏈，非文件宣稱）

### 2.1 新作正式鏈（本稽核主要對象）

```
tools/new_work_production.py
  └─ stage_story → build_director_plan（spec.style；無 content plugin 參與）
  └─ bootstrap_plugins（把 <data-dir>/plugins 逐位元複製進 run dir；source 唯讀）
  └─ require_plugins（硬性要求 3 個 plugin：voice.voxcpm2 / npr.illustration / blender.npr-scene）
  └─ auto_producer.run_job
       ├─ AUDIO_PREP：voice_audio_prep_executor → plugin_dispatch.dispatch(voice.voxcpm2_local)
       ├─ KEYFRAMES：_plugin_capable(KEYFRAMES) → plugin_dispatch(gen.npr_illustration)（核心 fallback 被禁用，fail-closed）
       ├─ CLIPS   ：_plugin_capable(CLIPS) → plugin_dispatch(gen.blender_animation)
       ├─ ASSEMBLE：core ffmpeg（可選 music-bed mix）
       └─ QC      ：_default_qc → review_video_qc.delivery_evidence + verify_delivery（9 項技術檢查）
  └─ receipt：stages（每 stage plugin/version）＋quality（anti-slop 81–110 ＋ creative A/B）＋four_track
```

證據：`tools/new_work_production.py:115-123,827-907,1019-1224,1969-2174`；`production/auto_producer.py:116-119,1827-1909,2132-2174,2568-2598`；`production/plugin_dispatch.py:54-75`。

系列續接／重用（非插件，但會影響 S3/S4 的證據流）：`series_preflight`（`tools/new_work_production.py:602-648`）在建 job 前跑 `tools/series_state.py` 的 anti-formula／continuity gate（`SeriesState.check_story:873+`），`apply_reuse:490+` 重用已驗收角色／聲線／風格；music bed 重用前重驗 asset SHA（`new_work_production.py:730-735`），不符即 fail closed。這層已有「重用＝先驗 SHA」的好範式，S4 應把同一原則延伸到 plugin 版本。

### 2.2 排程正式鏈（另一條 producer path，QC 較弱）

`tools/scheduled_production.py` 自己選 `gen.npr_illustration` plugin、重用已核准音軌，QC 以手寫 5 個 check（`probe/duration/audio/full_decode/color`）呼叫 `delivery_verdict`（`tools/scheduled_production.py:1433-1478,1837-1896`），**不是** `verify_delivery` 的 9 檢查。它與新作鏈共用同一個 verdict schema 名稱，但檢查內容不同。

### 2.3 插件生命週期與宿主（已存在）

- manifest 驗證：schema/id/version/kind/compat/settings/permissions/capabilities/entry/timeout/failure_class/idempotent/contracts/platform/conflicts/deps/output（`production/plugin_registry.py:430-561`）。
- 相容性：core/contracts/platform/conflicts/deps（`:592-685`）；選擇：enabled＋capability 精確字串比對，locked 優先再 priority（`:1110-1134`）。
- 安裝/更新/回滾/移除/索引/URL 下載/staged install/lock（`:736-1490,1569-2008`）。
- 隔離執行：stdin-json/1、env 白名單、stdout 上限、timeout 殺程序樹（`production/plugin_host.py:29-180,205-281`）。
- settings 合併與 schema 驗證後以 `request["settings"]` 傳入（`plugin_registry.py:1028-1054,1316-1353`）。
- 但：permissions 只宣告未強制（詳 §4 #15）；`output` schema 只有 0 個現役 manifest 使用（見下）；health 檢查存在但安裝流程不呼叫。

### 2.4 已安裝插件 vs 產線實際使用（2026-11-30 10:2x 唯讀查詢）

`<data-dir>/plugins\state.json`：

| plugin | version | enabled | capability | 新作產線是否使用 |
|---|---|---|---|---|
| voice.voxcpm2 | 1.1.1 | true | voice.voxcpm2_local | 是（AUDIO_PREP） |
| npr.illustration | 1.2.0 | true | gen.npr_illustration | 是（KEYFRAMES） |
| blender.npr-scene | 0.4.0 | true | gen.blender_animation | 是（CLIPS） |
| **asr.faster-whisper** | 1.0.0 | true | asr.faster_whisper | **否**（只在 capability_catalog／adaptive_deploy 推薦層出現） |
| **agent.external-cli** | 0.1.0 | true | agent.external_cli | 只在 dev-time story 生成（`new_work_production.py:1111` 等），非正式 QC |
| **content.ls5-core** | 1.0.0 | true | content.style-profiles | **否**（grep 全 repo 0 引用） |
| assistant.llama-cpp | 0.1.0 | false | assistant.local_llm | 否（且屬退役元件） |
| cloud.gemini-media | 0.1.0 | false | cloud.gemini_media | 否 |
| engine.comfyui | 0.1.0 | false | engine.comfyui | 否（退役） |

**這張表就是第 09 節的核心證據：核心不是「沒有可用能力」，而是「已安裝能力沒有被發掘、理解和接上流程」。**

---

## 3. 章節 09／10／12／15／16／17 對照

### 3.1 第 09 節：自主插件用途發掘 → MISSING

要求的完整鏈：能力發現 → 語意理解 → 適用情境推導 → 製片階段匹配 → 跨插件組合推導 → 確定性相容檢查 → 必要隔離驗證 → 效益確認 → 正式使用；且不得只靠名稱／固定分類／作者指定階段。

| 鏈結 | 現況 | 證據 |
|---|---|---|
| 能力發現 | 有 installed manifest 清單與 capability 字串；**沒有**「由任務需求反查可用能力」的入口 | `plugin_registry.list_plugins:1175-1210`、`installed_versions:361-370`；`select_plugin` 只接受 caller 已知道的 capability id |
| 語意理解 | 只有 manifest `i18n.purpose` 顯示用；核心不解析 | `plugin_entries:1276-1310`；`capability_catalog` 46 項是另一套 hardcode 清單 |
| 適用情境／階段匹配 | **固定映射**：`PLUGIN_STAGE_CAPABILITIES={"KEYFRAMES": ("gen.npr_illustration",), "CLIPS": ("gen.blender_animation",)}`；新作再用 `STAGE_PLUGINS` 寫死 plugin id | `production/auto_producer.py:116-119`；`tools/new_work_production.py:115-123` |
| 跨插件組合 | 沒有。stage machine 是固定順序；creative card 同時附到兩 stage 不算插件間資料協商 | `auto_producer.py:2977-2984`；`creative_binding.attach`（`plugin_stage_request:1907-1908`） |
| 相容檢查 | 有（core/contracts/platform/conflicts/deps） | `plugin_registry.check_compatibility:592-685` |
| 隔離驗證 | 有宿主隔離與 stage artifact 驗證 | `plugin_host.call:205-281`；`auto_producer._normalize_plugin_stage_result:2038-2122` |
| 效益確認 | 只有 creative card 的 A/B「有無卡」差異，且不是品質改善 | `new_work_production.creative_card_ab:1455-1516` |
| 正式使用 | 只有宣告式 capability + 固定映射，且要求 plugin id 完全相符 | `new_work_production.require_plugins:888-907`（`:897-906` 比對 plugin id） |

**反例（真實）：** `asr.faster-whisper` 已 enabled、manifest 明載 capability `asr.faster_whisper`、目的「語音辨識與時間戳」；但任何產線 stage 都不會選到它。另有第二套 capability 名稱：capability catalog 的是 `asr.faster_whisper_local`、`anim.blender_native`，與 plugin manifest 的 `asr.faster_whisper`、`gen.blender_animation` 沒有 mapping；`installed_report()` 還是用檔案路徑偵測而不是 plugin registry（`production/capability_catalog.py:769-847`），`adaptive_deploy` 也只用 catalog 的 hardcode 映射（`production/adaptive_deploy.py:55-78`）。`plugin_recommend.py` 雖有 intent/bundle 推薦，但 production/tools 無呼叫端（只有 tests 與 release build 腳本引用）。

**判定：MISSING（真實證據 R）**。

### 3.2 第 10 節：選擇與深度控制 → PARTIAL

| 要求 | 現況 | 證據 |
|---|---|---|
| 何時／為何用哪個插件 | 只有「這個 stage 有沒有 capability」；沒有內容判斷或理由記錄 | `auto_producer._plugin_stage_capability:1827-1866`；receipt 只記 selected plugin/version，不記 why |
| 參數控制 | settings schema type/enum/unknown-key fail-closed；creative card 白名單編譯到 request | `plugin_registry._check_value:1012-1054`、`configure:1137-1172`、`run:1316-1353`；`creative_binding` |
| 參數是否真的到達後端 | **部分沒有**：voice adapter 以 request 頂層 device/timesteps 優先（`adapter.py:102-103`），新作 executor 每次都送硬編碼 device/timesteps（`new_work_production.py:1108-1110`），使用者存在 registry 的 `device/timesteps` 設定被繞過；npr/blender 的 settings 亦不被消費（BACKEND-AUDIT-80 #71/#72） | 真實 take receipt：CLIPS creative 有到達（lens 35/50、camera locked/push、performance 0.6/1.5），但 voice settings 無證據 |
| 資源調度 | GPU lock（PID 感知）、plugin timeout、adaptive_deploy 硬體探測；new-work 無 VRAM 排程／佇列資源規劃 | `auto_producer.gpu_lock:395-433`；`plugin_host.call` timeout；`adaptive_deploy.probe_hardware:171+` |
| 深度控制（參數範圍/單位/互斥） | 只有型別/enum；無單位、範圍、互斥、座標系契約（voice 的 `sample_rate` minimum/maximum 是少數例外） | `plugin_registry.validate_manifest:457-468`；voice manifest `sample_rate` min/max |
| 驗收／校正釋放 | 驗收＝stage artifact 驗證＋delivery verdict；「釋放」＝stage 結束或人工 artifact action，沒有基於不確定性的自主釋放 | `auto_producer._ArtifactFence:733-1130`、`_honor_control:2872-2919` |

**判定：PARTIAL（R，參數繞過與 settings 不消費有真實收據／既有稽核證據）**。

### 3.3 第 12 節：自適應校正閉環 → PARTIAL

要求：觀測→診斷→候選→隔離驗證→品質比較→採納或回退，不得無限循環、不得單次成功永久升權。

| 鏈結 | 現況 | 證據 |
|---|---|---|
| 觀測 | stage 失敗/成功、delivery verdict、artifact SHA、creative A/B | `auto_producer:3011-3137`；`new_work_production._quality_audit:1680-1864` |
| 診斷 | 失敗分類（failure_class / reason code / taxonomy）＋issue KB 規則；語意根因未做 | `auto_producer._ARTIFACT_FAILURE_TAXONOMY:138-147`、`issue_knowledge_base.classify_and_match_rule:610-631` |
| 候選 | retry 同一 stage（最多 `max_stage_retries`）；L1 將受影響 slot 隔離；**沒有多候選比較** | `auto_producer:3054-3113`；`issue_knowledge_base._regenerate_slots:792-836` |
| 隔離驗證 | L1 先搬到 `repair-quarantine/` 再重生；artifact fence 先驗 SHA 再 materialize | 同上；`auto_producer._materialize_stage_artifacts:1949-2037` |
| 品質比較 | **沒有**（重試成功即接受） | `auto_producer:3086-3105` |
| 採納／回退 | 只有失敗才保留舊路徑；成功即覆寫；G3 修復後只量 suspects，不是品質分數；無「新候選較差就回退」 | `auto_producer._consistency_gate:2797-2858` |
| 有界 | 重試上限、L1 budget=1、KB 斷路器；**無退避**；G3 預設關閉 | `skill_contracts.json` retry_policy；`issue_knowledge_base.REGENERATE_SLOT_BUDGET:787`、`MAX_SAME_ERROR_RETRIES`；`auto_producer:2654-2655`（flags default OFF） |

**判定：PARTIAL（C）**。

### 3.4 第 15 節：多模態辨識／品質評估／缺陷定位／根因 → PARTIAL

| 能力 | 現況 | 證據 |
|---|---|---|
| 時間定位（ms 區間） | 有：full decode 產生 black／quiet／suspected-freeze 的 ms 區間；take 實例 quiet `[[1971,2430],[5465,6071]]` | `review_video_qc.detected_intervals:30-55`、`freeze_intervals:56-84`、`decode_story_scan:85-124`；`delivery_checks:299-324` |
| 影格定位 | 有逐鏡 frames／cut 位置、freeze 比例；G3 輸出 suspect shot 編號與 keyframe adherence | `new_work_production._quality_audit:1724-1738,1801-1836`；`auto_producer._measure_consistency:2754-2794`；`continuity.keyframe_adherence:163-175` |
| 區域定位 | **工具存在但零消費者**：`shot_region_qc.crop/scan` 可裁切 ROI、track template、輸出 frame 區間；全 repo 無 import、無測試 | `production/shot_region_qc.py:16-115` |
| 跨鏡/連續性 | 有 pixel metrics/keyframe adherence/cut continuity，但需 `LS5_CONSISTENCY_GATE=1`，且非阻塞 | `production/continuity.py:63-175`；`auto_producer:2654-2655,2797-2858` |
| 語音辨識 | **能力已安裝但不在產線**：ASR plugin 可回 segments；舊 film/comedy 路徑有自己的 ASR（`last_day_audio_scan`、`locked_dialogue_review`），新作完全沒用 | `<data-dir>/plugins\asr.faster-whisper\versions\1.0.0\adapter.py`；`production/last_day_audio_scan.py:1-36`；`production/locked_dialogue_review.py:30-64`；新作 import 清單 `new_work_production.py:97-107` |
| 視覺語意 | 有 `local_vision_review`（gemma-4 E4B、yes/no/unclear、crop_percent），但只在舊 film pipeline；且用 llama.cpp（工作單禁止再引入／應退役） | `local_vision_review.py:37-45,71-158,177-198`；`production/film_pipeline.py` 為其消費者；BACKEND-AUDIT-80 #70 列為 FAIL |
| 確定缺陷／可能缺陷／藝術偏好／無法判定 | **沒有**：delivery verdict 只有 PASS/FAIL；anti-slop 有 `judgment_required/measured_support/blocked_by_assets/not_applicable/pass/fail`，但那是 81–110 的敘述審查，不是缺陷定位信心分類 | `new_work_production._anti_slop_items:1553-1677`；`review_video_qc.delivery_check:243-245` |
| 根因 | 只有 stage failure code；沒有「缺陷→stage／plugin／參數」的因果診斷 | `auto_producer:3106-3137` |

**判定：PARTIAL（R；語意／區域／信心分類缺）**。

### 3.5 第 16 節：精確局部修復 → PARTIAL

| 要求 | 現況 | 證據 |
|---|---|---|
| 保留已驗收成果 | 有：artifact fence 支援 lock/adopt/reject/select、stale runner CAS、鎖定成果被覆寫時保留候選並回報衝突 | `auto_producer._ArtifactFence:733-1130`、`artifact_action:1218-1318`、`_honor_control:2872-2919` |
| 只失效受影響下游 | 有：replace 未鎖定 artifact 會 mark 下游 stages stale；測試存在 | `_mark_stages_stale:698-706`、`artifact_action:1296`；`tests/test_auto_producer_control.py:222` |
| 局部單元 | 只有「stage／slot（shot）／artifact」級：L1 REGENERATE_SLOT、G3 逐鏡重生；**沒有時間區段或畫面區域修復** | `issue_knowledge_base:792-836`；`auto_producer._consistency_gate:2797-2858` |
| 修復順序（參數→局部→區段→鏡頭→模型替換） | **沒有**升級/降級順序，也沒有「先改參數」路徑；失敗即同 stage 重試或重生 slot | `auto_producer:3054-3113` |
| 修復前後比較 | G3 修完只重測 suspects；不是品質比較；預設關閉 | `auto_producer:2845-2858` |
| 真實修復案例 | 本輪未找到「已驗收成果被局部修復且保留」的正式產物案例；現有為測試（C） | `tests/test_auto_producer_control.py:222,414`；`tests/test_issue_knowledge_base.py:200` |

**判定：PARTIAL（C）**。

### 3.6 第 17 節：效益歸因 → PARTIAL

| 要求 | 現況 | 證據 |
|---|---|---|
| 是否測到插件真的改變輸出 | **有**：creative card A/B（同 timeline，有卡／無卡兩次執行），`effective = sha256_differ or RGB delta>1`；真實 take1 兩 stage 都 effective | `new_work_production.creative_card_ab:1455-1516`；`<voice-workdir>-rate-fix\formal\take1\receipt.json` `quality.creative_ab` |
| 是否證明「變好」 | **沒有**：A/B 只證明不同（sha 或 RGB 差），沒有品質指標或偏好比較；完全沒卡的變體甚至可能更好 |
| 是否歸因到 plugin | 失敗：stage 有 `stage_plugin.fallback`／plugin `last_outcome`；品質：**沒有**。delivery checks 與 plugin/stage 無連結；four_track 只轉述 creative A/B 與 creative 阻礙 | `auto_producer._with_stage_plugin_fallback:2125-2129`；`plugin_dispatch.py:70-75`；`plugin_registry.record_outcome:353-359`；`new_work_production._four_track:1867-1926` |
| 淘汰無效使用 | 沒有：沒有使用次數/效果/成本統計；`last_outcome` 只有最後一次成功/失敗 | 同上 |
| voice/ASR 的效果 | 沒有 A/B；voice 1.1.0→1.1.1 的改善是 ASR 證據（0.0→1.0），但這不是產線量測，也不是自動歸因 | `RESULT-voice-rate-fix.md` §3.1 |

**判定：PARTIAL（R；effect 有、quality attribution 無）**。

---

## 4. 第 21 節：20 項缺口矩陣

> 判定是「保護／能力目前是否存在」，不是「問題是否可能發生」。R＝有真實產物／收據／事故；C＝程式＋測試；S＝僅結構風險。

| # | 缺口 | 判定 | 現況機制／缺口（file:line） | 證據等級 |
|---|---|---|---|---|
| 1 | 插件宣告與實際能力不符 | **PARTIAL** | manifest 驗證只到結構（`plugin_registry.py:430-561`）；`require_plugins` 只驗 manifest/entry/compat/檔案 SHA，不驗行為（`new_work_production.py:827-907`）；adapter 宣告 settings 可不消費（BACKEND-AUDIT-80 #71/72）；bundled 驗收殘留「README 說 LS5_BLENDER、宿主不傳」（`BUNDLED-PLUGIN-ACCEPTANCE.md` §摘要/§殘留） | **R**：voice 1.0.0/1.1.0 宣告 16 kHz、實際 48 kHz 波形（`RESULT-voice-rate-fix.md` §1） |
| 2 | 核心無法發掘未預先指定用途 | **MISSING** | 固定 stage→capability→plugin id（`auto_producer.py:116-119`；`new_work_production.py:115-123`）；capability 精確字串比對（`plugin_registry.py:1110-1134`）；推薦模組 `plugin_recommend.py` 無 runtime 呼叫；`adaptive_deploy` 只按使用者意圖／硬體推薦（`adaptive_deploy.py:55-78,1178-1196`） | **R**：enabled 的 ASR／content plugin 完全未使用（`<data-dir>/plugins\state.json`；take receipt `installed_versions` vs `stages`） |
| 3 | 插件知識已載入但未影響成果 | **PARTIAL** | capability catalog 46 項、plugin_entries 合併到 web catalog（`capability_catalog.py:810-847`；`adaptive_deploy.catalog_payload:1160-1175`）；但 new-work 不 import catalog（`new_work_production.py:97-107`），director plan 只讀 spec.style（`:458-557`）；`content.ls5-core` 0 引用；catalog 與 manifest capability 兩套命名（`asr.faster_whisper_local` vs `asr.faster_whisper`） | **R**：content plugin enabled 但無任何產線效果 |
| 4 | 跨插件資料語意、單位及座標不一致 | **PARTIAL** | request 有 fps/shots/frames（`auto_producer.py:1869-1909`）；creative binding 傳 camera 座標/lens（`creative_binding.py`；take1 `creative_reply.applied`）；manifest `output` schema 支援但**所有 5 個 plugins-work manifest 都沒宣告**（實查 false）；無單位/座標/時間基準契約；capability id 兩套 | C（無真實不一致事故） |
| 5 | 契約版本更新破壞舊插件 | **PARTIAL** | `CONTRACTS={"plugin_api":"1.0.0","capability":"1.0.0","data":"1.0.0"}`（`plugin_registry.py:55`）；manifest 可宣告 `contracts`、`check_compatibility` 會擋（:592-645），但所有現役 manifest 未宣告；無 migration/升級驗收，只有 voice 1.0.0 wire 相容測試（`tests/test_voice_rate_fix.py`） | C |
| 6 | 參數未真正傳入生成後端 | **PARTIAL** | settings 合併/schema 驗證有（`plugin_registry.py:1028-1054,1316-1353`）；creative params 到 CLIPS 有實證（take1 `creative_reply` lens/camera/performance）；但 voice 的 registry settings device/timesteps 被 request 頂層硬編碼值優先（`new_work_production.py:1108-1110`＋`adapter.py:102-103`）；npr/blender settings 不消費（BACKEND-AUDIT-80 #71/72）；bundled 殘留 env 不生效 | **R** |
| 7 | 模型或資產更新後錯誤沿用快取 | **PARTIAL** | 有內容尋址快取：series music 重用前重驗 asset SHA（`new_work_production.py:730-735`）；下載快取驗 SHA（`plugin_registry._verify_cached_digest`）；但 job artifact 重用不記 plugin/model 版本（`auto_producer._normalize_plugin_stage_result:2106-2122` 的 `stage_plugin` 無 version；stages receipt 有 version 但非 reuse key）；無 plugin 升級後 stale 測試 | C（無真實事故） |
| 8 | 資料庫與實際產物不一致 | **EXISTS（核心）** | artifact fence 驗 token/revision/SHA，materialize 前先驗；COMPLETED 必須重驗 delivery verdict 與 receipt（`auto_producer.py:2601-2648`；`review_video_qc.delivery_receipt_problems:370-416`）；實測 take1 master 檔 SHA `DB219F…` 與 receipt `master.sha256` 相符；殘留：`import_queue_work` 兩段交易窗口（BACKEND-AUDIT-80 #66） | **R**（master↔receipt） |
| 9 | 遠端逾時造成重複生成或扣款 | **MISSING（端到端）** | `record_paid_call` 有 SUBMITTING→CONFIRMED/UNKNOWN 與 request SHA、UNKNOWN 禁止重送（`auto_producer.py:477-550`）；`adaptive_router` 有 reserve/commit/unknown/reconcile quota（`adaptive_router.py:240-387`），但 **production 無任何呼叫端**（grep 只有模組本身與測試）；new-work 明確 `allow_paid_apis=False`（`new_work_production.py:2035,2099`）；provider story 生成沒有 reserve_quota | C（未發生付費事故，因為目前不付費） |
| 10 | 過期租約仍可提交成果 | **EXISTS** | BEGIN IMMEDIATE claim、token+lease、heartbeat、CAS `_update_job`、stale runner 拒絕、測試 stale CAS（`auto_producer.py:319-338,341-379,1757-1769`；`tests/test_auto_producer_control.py` stale tests；BACKEND-AUDIT-80 #65/#77 PASS） | C |
| 11 | 取消插件後殘留程序及 GPU 占用 | **PARTIAL** | plugin_host 超時/超量/nonzero 即 taskkill /T＋finally 再殺（`plugin_host.py:54-73,152-163,268-281`）；GPU lock PID 感知、finally 解鎖（`auto_producer.py:395-433`）；但使用者 cancel 只在 stage 邊界生效，不會終止正在跑的 plugin/Blender；無 Windows Job Object 綁孫程序（BACKEND-AUDIT-80 #68） | C |
| 12 | 中文、空格及長路徑不相容 | **MISSING（未驗證）** | plugin host 以 `-X utf8`＋`PYTHONUTF8=1` 啟動、env 白名單（`plugin_host.py:34,50-51,222-225`）；release／i18n 有中文內容；但**查無 CJK／空格／長路徑的端到端驗收或測試**（grep 無 dedicated test；`ACCEPTANCE-100-v214` 是 ASCII 隔離根） | S（無真實事故，也無驗證） |
| 13 | 休眠、斷電、重啟後無法續接 | **PARTIAL** | job 重啟可從 persisted stage/artifact 續跑（`tests/test_auto_producer.py:74`；BACKEND-AUDIT-80 #69）；但 Studio `/run` 預設 `allow_resume_running=False`，stale RUNNING 無法由 `/run` 接管（BACKEND-AUDIT-80 #69）；`.local` 的 headless-wake 收據屬候選線，未整合；無真實斷電測試 | C |
| 14 | 插件文件污染核心指令 | **PARTIAL** | 沒有把 plugin README/purpose 讀入 prompt 的路徑（grep 無）；唯一 LLM 上下文建構器白名單化、硬字元預算、redaction（`production/repair_assistant.build_minimal_context:143-181`）；但只有這個入口有防護，無通用 ingestion guard／測試 | C |
| 15 | 插件權限過大及不安全模型載入 | **PARTIAL** | permissions 只宣告不強制（`validate_manifest:460-465,557` 只轉 bool；`plugin_host` 不以 permissions 限制 fs/net/exec，只有最小 env）；`validate_for_distribution` 只掃 license/私有副檔名/憑證字串（`plugin_registry.py:1493-1517`）；模型載入：voice worker 直接載 `<models-dir>/VoxCPM2` 無供應鏈檢查；`model_supply_chain_guard.py` 只在 `<internal-root>` 根、不在本 baseline worktree；舊 vision 有 SHA provenance（`local_vision_review.py:81-86`）但屬 llama.cpp 退役路徑 | C（無真實事故） |
| 16 | 對白、影格、音訊及時間軸不一致 | **PARTIAL** | 有 cue-in-shot 檢查（`production/auto_producer.py:2433-2444` `_require_cues_inside_shots`，於 `:2445+` `_assemble_soundtrack` 內使用）、字幕契約（`_quality_audit` subtitle_ok）、duration/frames/audio sample 數檢查（`review_video_qc.delivery_checks:313-318`）；**但對話窗直接採 WAV 標頭時長且「越大越優先」**（`_default_audio_prep:2273-2307`；測試 `tests/test_new_work_production.py:370` 明文固化），沒有「與計畫／文字長度合理性」交叉檢查；真實 3× 慢母帶 9/9 PASS | **R**（final-blender3、takes-run1） |
| 17 | 品質評估錯誤拒絕合格成果 | **MISSING（無證據）** | 無近期誤拒案例；目前風險反而偏向「誤放寬」：quiet/freeze 永遠 PASS（`delivery_checks:319-321`）；black 硬失敗、freeze/quiet 只記錄；anti-slop #106 可判 fail 但非交付 gate（`_anti_slop_items:1643-1657`）；沒有 waiver/容差/人工覆核路徑 | S（無真實案例；方向是 false accept） |
| 18 | 無法證明插件實際改善品質 | **PARTIAL** | creative A/B 存在且真實 effective（take1 receipt）；但只證明輸出不同、不是變好；只涵蓋 KEYFRAMES/CLIPS；voice/ASR 無 A/B；delivery verdict 無 plugin 歸因 | **R** |
| 19 | 自適應校正與多層重試無法收斂 | **PARTIAL** | retry 有上限（max_stage_retries=2、plugin dispatch MAX_ATTEMPTS=2、scheduled QC 2 次；無 backoff、無 exception→reason 完整映射）；L1 budget=1＋斷路器（`issue_knowledge_base:787,839-862`）；G3 預設關閉；無收斂判準／候選比較 | C |
| 20 | 局部修復破壞其他已驗收成果 | **EXISTS（機制）** | fence lock/adopt/reject、conflict 保留、只 mark 下游 stale、G3 跳過 locked clips、KB 隔離區保留原件；測試 `test_replacing_unlocked_artifact_invalidates_only_downstream_stages`、`test_rejected_artifact_is_quarantined_before_recompute`、`test_kb05…`；無正式產物真實案例 | C（測試證據） |

### 4.1 哪些缺口有「真實證據」現在就成立

**7 項：** #1、#2、#3、#6、#8、#16、#18。其餘：10／20 有程式＋測試（C）；9／12／17 目前無端到端證據（S）；4／5／7／11／13／14／15／19 有部分程式但無真實事故（C）。

特別注意：#17 沒有「誤拒」真實案例；**真正已發生的是誤接受**（#16/#18 的同一支母帶）。若要處理「品質判斷」優先序，應先修 false accept，不要先建誤拒補償。稽核期間的 `INVALIDATED.md` 把 #16 從單點擴成批次：11 支 1.0.0／1.1.0 母帶列作廢（保留原檔）；其中已核對 `final-blender3`（master `9af48e78…`）與 `quality-freeze`（master `143f42ad…`）兩支的 delivery verdict 都是 9/9 PASS。新 valid 母帶 `b03b6f51…` 與其 ASR 證據證明「可量測」，但量測仍在管線外。

---

## 5. 直接回答（任務指定問題）

### Q1：核心會不會推斷 manifest 宣告階段以外的插件用途？

**不會。** 插件選擇由三層固定映射構成：

1. `production/auto_producer.py:116-119` 的 `PLUGIN_STAGE_CAPABILITIES`（stage→capability 字串）；
2. `production/auto_producer._plugin_stage_capability:1827-1866` 的 capability→installed plugin 查詢；
3. `tools/new_work_production.py:115-123` 的 `STAGE_PLUGINS`（stage→capability＋plugin id），`:897-906` 還要求 plugin id 完全等於預期。

沒有「任務需求→能力候選→隔離試用→效益確認」的推導。已安裝的 `asr.faster-whisper`、`content.ls5-core` 是反例：能力存在、enabled、有 manifest purpose，但核心不會把它們用到 QC／內容策劃。

### Q2：核心會不會依內容組合多個插件？

**不會。** stage machine 是固定線性順序（`auto_producer.py:2977-2984`），插件之間沒有資料交換協商；`creative_binding` 只是同一張導演卡分別附到 KEYFRAMES/CLIPS 兩個 stage（`_plugin_stage_request:1907-1908`），不是跨插件組合推導。音樂 bed＋voice 的組合是核心確定性混音（`series_music.py`），不是「選插件組合」。

### Q3：會不會量測插件是否真的改變輸出（A/B／effective）？

**有，但只限 creative card 與兩個 stage。** `new_work_production.creative_card_ab:1455-1516` 對同 timeline 跑「有卡／無卡」，以 `sha256_differ` 或 mid-frame mean-RGB 最大差 >1 判 `effective`；真實 take1 receipt 的 `KEYFRAMES`、`CLIPS` 都是 `effective=true`（RGB delta 4.8/7.0、4.94/9.98）。限制：這只證明「輸出不同」，不是「品質更好」；voice、ASR、music 沒有同類量測；也沒有「插件 A vs 插件 B」的選擇比較。

### Q4：會不會把品質／失敗歸因到插件？

- **失敗**：部分。stage 失敗會記 `failure_code/stage`；plugin 失敗會回 `via=core＋fallback_reason`／`stage_plugin.fallback`；plugin state 只留 `last_outcome`（`plugin_dispatch.py:70-75`、`plugin_registry.record_outcome:353-359`）。沒有「這個缺陷是 plugin vX 的哪個能力造成」。
- **品質**：沒有。delivery verdict 的 9 個 check 不攜帶 plugin/stage 來源；`four_track` 只是把 creative A/B 與 creative blocked 原因並列（`new_work_production._four_track:1867-1926`）。voice 3× 慢的案例最後是靠 ASR 才發現，不是靠產線歸因。

### Q5：有沒有帶證據的缺陷定位（時間／幀／區域）與保留已驗收成果的局部修復？

- **時間／幀**：有。full decode 產生 black/quiet/freeze 的 ms 區間；receipt 有逐鏡 frames/cut/freeze ratio；G3 有 suspect shot 與 keyframe adherence 證據。
- **區域**：有工具但未接線。`production/shot_region_qc.py` 可 ROI 裁切、template 追蹤、輸出 frame 區間，但全 repo 無 import、無測試。
- **角色／物品**：只有像素級跨鏡差異（`continuity.py`）與舊 vision 路徑（`local_vision_review`，llama.cpp，不在新作）；沒有角色/道具/語意缺陷定位。
- **局部修復**：機制在 artifact/slot 級存在且保留 locked/adopted 成果、只失效下游（fence、L1、G3）；但沒有鏡頭內區段／區域修復，也沒有「參數優先」的修復順序；G3 預設關閉。**因此「有定位證據、有保護機制，但兩者沒有接成閉環」＝ PARTIAL。**

### Q6：交付 verdict 含語意／美學檢查，還是只有技術？

**只有技術。** `ls5-delivery-verdict/1` 的 9 檢查（`review_video_qc.delivery_checks:299-324`）：

`video`（codec/尺寸/pix_fmt）、`frames`（full decode 到達 frame）、`fps`、`duration`（±0.25s）、`audio`（stream 存在＋samples 容差）、`black`（硬失敗）、`quiet`（永遠 PASS，只記區間）、`freeze`（永遠 PASS，只記區間）、`color`（BT.709 標記，可用 env 切 legacy）。

語意／美學在**另一個非 gate**的 `quality.anti_slop`（81–110）：17 項 `judgment_required`、4 項 `blocked_by_assets`、3 項 `measured_support`、2 項 pass（take1 實例）；它們不影響交付是否通過。`four_track.CREATIVE` 也仍 blocked。**所以「可播放」與「可看好」目前是兩件事，後者沒有自動 gate。**

### Q7：20 項缺口現在有哪些有真實證據？

見 §4.1：**#1、#2、#3、#6、#8、#16、#18 共 7 項**。其餘 13 項只有程式／測試證據或尚無案例；其中 #9（重複扣款）目前因 new-work 完全不付費而尚未發生，不代表已安全；#12（CJK/空格/長路徑）、#17（誤拒）沒有真實證據。

---

## 6. 真實案例解剖：voice 取樣率錯標 → 3× 慢母帶通過 9/9

### 6.1 根因（已修在 plugin 1.1.1，核心未修）

VoxCPM2 的 audio VAE 以 16 kHz encoder、48 kHz decoder 運作，`VoxCPM2Model.sample_rate=48000`；但 1.0.0／1.1.0 worker 以 `getattr(model,"sample_rate",0) or 16000` 解析，外層 `voxcpm.VoxCPM` 沒有 rate 屬性 → 每支 48 kHz 波形被寫進 16 kHz WAV 標頭；波形未重取樣，只是標錯。證據：`RESULT-voice-rate-fix.md` §1；`plugins-work/voice-voxcpm2-v1.1.1/worker.py:1-22,61,88-104`；1.1.1 修正 `3a017c4`。

### 6.2 為什麼品質管線沒抓到

| 檢查 | 舊母帶實際值 | 結果 |
|---|---|---|
| delivery verdict `audio` | AAC 48 kHz mono、samples = frames×rate/fps 容差內 | PASS（它只驗「有音軌且樣本數對」） |
| `duration` | master 與 timeline 一致（timeline 已被 16k 標頭拉長） | PASS（一致但錯） |
| `quiet`／`freeze` | 有區間；freeze 甚至覆蓋 3.75–45.5 s | PASS（只記錄） |
| 字幕契約 | 字幕随 timeline 拉長，仍不重疊、每行 ≤12 字 | PASS |
| shot plan | basis=`dialogue-window`（378/306 frames）而非 planned（138/116），但沒有規則禁止 | 無檢查 |
| 可辨識性 | 本機 ASR 相似度 0.0/0.071/0.0/0.167 | 不在產線 |

**核心缺陷不是「沒有 ASR」，而是「有三個可用的確定性訊號（文字字數、計畫鏡長、plugin 回報 rate）卻沒有交叉檢查」**：

1. 文字→預期時長：`SPEECH_MS_PER_CHAR=180`（`new_work_production.py:166`）；舊 WAV 是預期 2.4–4.7 倍。
2. 計畫→對話窗：舊 shot1 對話窗 15360 ms vs 計畫 5730 ms（2.68×）。
3. plugin 回報 rate 與 WAV 標頭：1.0.0 不回報，1.1.1 有 `sample_rate/sample_rate_source`；核心兩者都沒比對。

### 6.3 現有數字對照（同一 spec）

| 項目 | 1.1.0（壞） | 1.1.1（好） |
|---|---|---|
| TTS header rate | 16000（4/4） | 48000（4/4） |
| raw ms（4 句） | 5280/10080/8160/4320 | 1760/3360/2720/1440 |
| shot frames | 378／306 | 138／116 |
| shot basis | dialogue-window | planned |
| master frames／秒 | 684／28.5 s | 254／10.583 s |
| delivery verdict | **9/9 PASS** | 9/9 PASS |
| 本機 ASR 相似度（乾淨 TTS） | 0.0/0.071/0.0/0.167 | 0.667/0.583/1.0/0.4 |
| 本機 ASR 相似度（交付母帶，含音樂） | — | 0.667/0.917/0.818/0.182（整軌 0.675） |

證據：`<voice-workdir>-determinism\takes-20261130\run1\receipt.json`；`<voice-workdir>-rate-fix\formal\take1\receipt.json`；`<voice-workdir>-music-final\take1\receipt.json`（`b03b6f51…`）；`RESULT-voice-rate-fix.md` §3–§5；`RESULT-final-master.md` §1/§4；`development/VOICE-MUSIC-FINAL.md`。

### 6.4 同類風險面

同一結構性缺口可發生在：TTS 換模型／換版本（rate、frame count）、變聲/對嘴輸出、音樂 bed 的 rate/長度、字幕時間軸、任何「plugin 回報 metadata 與產物實際內容不一致」的 adapter。**因此修補必須是「核心契約＋確定性 gate＋辨識 gate」三層，而不是只修 voice plugin。**

---

## 7. Top 5 最小高價值切片

> 原則：只加必要契約與檢查，不新增核心／DB／排程器／插件管理器；重用既有 `plugin_registry`、`plugin_dispatch`、`auto_producer`、`review_video_qc`、`issue_knowledge_base`、`series_music`、`capability_catalog`。LOC 為估計，不含測試與文件。

### S1（最高優先，P0）輸出契約＋確定性音訊 sanity＋ASR 辨識 gate

**防的就是 voice-rate 類缺陷。**

- **插入點**
  1. `plugins-work/voice-voxcpm2-v1.1.1/manifest.json:18-48` 增加既有 `output` JSON-schema（`{"type":"object","required":["ok","sample_rate","sha256"],...}`）；`plugin_registry.run:1351-1353` 已會驗證，不用新機制。
  2. `tools/new_work_production.py:1124-1155`（每句 WAV 寫完、append 之前）新增 `_audio_contract_check`：用標準庫 `wave` 讀 header rate，要求 `header_rate == reply["sample_rate"]` 且 `reply["sample_rate"]` 符合 manifest 契約；不符 → `AutoStageError("AUDIO_RATE_CONTRACT")`。
  3. `tools/new_work_production.py:1156-1186`（`_speech_extent_ms` 迴圈後）新增 `_speech_budget_check`：`expected_raw = len(text) * SPEECH_MS_PER_CHAR`；`raw_ms > 2.2×expected_raw` 或 `speech_ms > 1.6×planned_ms` → `AUDIO_DURATION_SUSPECT`（附 line index、text、raw/speech/planned、ratio）。`production/auto_producer._default_audio_prep:2273-2290` 對其他 caller 同步套用同一容忍帶。
  4. 同一位置（或一個小 helper `_recognition_gate`）透過 `plugin_dispatch.dispatch(data_dir,"asr.faster_whisper",{"audio":str(wav),"language":"zh"}, fallback_forbidden)` 取得 segments（安裝版 adapter 契約：`<data-dir>/plugins\asr.faster-whisper\versions\1.0.0\adapter.py`）；用既有 `normalize`（從 `production/last_day_audio_scan.py:19-26` 抽成無 faster_whisper 依賴的共用函式，順便讓 `locked_dialogue_review` 重用）＋`SequenceMatcher`。**判定用「四句最大值 <0.35」或「整軌相似度 <0.35」的聚合規則，不逐句硬失敗**；逐句分數照記，低分句標 advisory。理由：已知合格的含音樂母帶 line 3 僅 0.182（短句 ASR 幻覺），逐句硬失敗會誤拒合格母帶；舊壞母帶四句最大值為 0.167、整軌 0.063，仍會被擋下。結果寫入 voice_tts／quality 證據。
  5. 若 ASR plugin unavailable：正式 new-work **fail closed**（不可靜默略過）；另可保留 `LS5_ASR_GATE=0` 僅供隔離重現，且 receipt 必須記 `unverified`。
- **重用**：`plugin_dispatch`、`plugin_host`、`plugin_registry.run`、現有 ASR plugin、`review_video_qc`（不需改 verdict）。
- **LOC**：約 120–180（含 helper）＋ manifest 10 行＋共用 normalize 抽離 15 行。
- **驗收測試**（新增 `tests/test_audio_contract_gate.py`）：
  - `test_manifest_output_requires_rate_and_sha`（回覆缺欄位 → protocol_error）
  - `test_rate_contract_rejects_header_mismatch`（回報 48000、WAV 標頭 16000 → fail closed）
  - `test_speech_budget_rejects_three_times_slow_window`（文字 12 字、raw 5280ms → fail；1.1.1 1760ms → pass）
  - `test_speech_budget_rejects_dialogue_window_over_plan`（378 vs 138 frames → fail）
  - `test_recognition_gate_rejects_unintelligible_max_similarity`（fake ASR 回無關文字、四句最大值 <0.35 → fail）
  - `test_recognition_gate_does_not_fail_a_good_master_with_one_short_line`（good 母帶 line3 0.182、最大值 1.0 → pass；以 `b03b6f51` 實測分數做 fixture 期望）
  - `test_recognition_gate_records_similarity`（pass 時 receipt 有逐句 score）
  - `test_asr_unavailable_fails_closed_in_formal_new_work`
  - `test_full_pipeline_rejects_slow_voice_before_qc`（fake plugin 產 3× WAV → 無 master、job 非 COMPLETED）
- **為何不是「測試數造假」**：gate 以真實 WAV header/時長/ASR 輸出判定；用 1.0.0 舊 plugin 重跑必須 fail，用 1.1.1 必須 pass。
- **風險／回滾**：可能對極慢/極快 TTS 誤判 → 容忍帶先用寬（2.2×/1.6×）並把 detail 寫入 receipt；用旗標或 revert 單一 commit 回滾。ASR plugin 不可用時 fail closed 會使正式產線停下，需在文件明列。

### S2（P0/P1）交付 verdict 收斂＋辨識／速率證據（不破壞舊 verdict）

- **插入點**
  1. `tools/scheduled_production.py:1837-1896`：把手寫 5 check 改為 `module.verify_delivery(ctx.master_path, frames=ctx.total_frames, fps=FPS, expect_color=ctx.delivery_color_enabled, evidence=...)`；保留 `_validate_master_probe` 與 approved-master 比對。
  2. `production/review_video_qc.py:299-324` **不改既有 9 個 check id**（避免舊 receipt 重驗失敗）；新增 additive receipt 欄位 `recognition`／`speech_rate`（由 S1 的 evidence 產生），並把 quiet/freeze 從「永遠 PASS」改成「PASS＋`advisory` 標記」，不改 ok 判定。
- **重用**：`delivery_evidence`、`verify_delivery`、`delivery_receipt_problems`、S1 helper。
- **LOC**：約 60–100。
- **驗收**：`test_scheduled_production` 既有 QC 測試全過；新增 `test_scheduled_verdict_matches_verify_delivery_ids`（9 id 一致）、`test_recognition_evidence_is_additive_and_does_not_break_old_receipts`、`test_quiet_freeze_are_advisory_not_hard_fail`。
- **風險**：scheduled 路徑多一次 decode → 時間成本；用既有 decode evidence 重用。舊 approved master 重驗不受影響（check id 不變）。

### S3（P1）能力身分統一＋資料驅動 stage 綁定＋使用帳本（用途發掘最小步）

- **插入點**
  1. `production/capability_catalog.py:810-847`：`installed_report(data_dir=None)` 增加 plugin registry 來源（enabled plugin 的 capability），並為 catalog entry 增 optional `plugin_capability` 映射，修 `asr.faster_whisper_local` ↔ `asr.faster_whisper`、`anim.blender_native` ↔ `gen.blender_animation` 這類不一致。
  2. `production/plugin_registry.py:1110-1134` 增加 `capabilities(data_dir)`（capability→可選 plugin 清單）；`tools/new_work_production.py:115-123,888-907` 只要求 capability，不再要求 plugin id；`auto_producer.PLUGIN_STAGE_CAPABILITIES` 由 capability 清單組成（仍可保留 stage 名稱，但 plugin 由 capability 解析）。
  3. 使用帳本：`plugin_registry.record_outcome` 已有 last_outcome；在 receipt 增 `plugin_use`：`installed/loaded/invoked/effective` 四態＋capability/stage/version/次數/證據；effective 只由 A/B、S1 recognition 或明確量測給定。
- **重用**：`plugin_registry`、`capability_catalog`、`adaptive_deploy`、現有 receipt stages。
- **LOC**：約 100–150。
- **驗收**：`test_capability_registry_and_catalog_ids_align`；`test_stage_plugin_selected_by_capability_not_id`（fake plugin 不同 id、同 capability → 被選）；`test_installed_report_sees_registry_plugins`；`test_receipt_records_installed_loaded_invoked_effective`；`test_unknown_capability_fails_closed`。
- **風險**：改 selection 可能影響正式 plugin 選擇 → 先以「同 capability 多 plugin 時 priority/locked 規則不變」＋舊 id 相容 fallback；可單 commit revert。

### S4（P1）plugin/model 版本感知的 artifact 重用＋品質證據歸因

- **插入點**
  1. `production/auto_producer.py:2106-2122` 的 `stage_plugin` 加 `plugin_version`／`manifest_sha256`（或 artifact control entry），在 stage 完成時寫入；`run_job:2936`／resume 前比較已記錄版本與目前 installed 版本。
  2. 版本不同時：未鎖定 artifact → 標記 stale 並要求重跑（不可靜默沿用）；已 lock/adopt → 保留原成果、記 conflict／`stale_inputs`（不覆寫），交人工決定（延續 #20）。
  3. `tools/new_work_production._quality_audit:1680-1864` 增 `attribution`：把 delivery check id → 可能 stage/artifact/plugin（audio→AUDIO_PREP/ASSEMBLE；black/freeze→KEYFRAMES/CLIPS；color→ASSEMBLE），只列「證據連結」不宣稱因果；creative A/B 仍然只作 effect 證據。
- **重用**：`_ArtifactFence`、`_mark_stages_stale`、`_artifact_specs`、`_quality_audit`、`creative_ab`。
- **LOC**：約 80–120。
- **驗收**：`test_plugin_upgrade_marks_unlocked_artifact_stale`；`test_plugin_upgrade_keeps_locked_artifact_and_reports_conflict`；`test_quality_attribution_links_checks_to_stages_without_causality`；`test_plugin_use_ledger_survives_restart`。
- **風險**：升級後重跑成本；用 stale 標記＋人工確認，不自動刪除。

### S5（P2）L0 宣告式 content plugin 載入器＋接上 `content.ls5-core`

- **插入點**
  1. `production/plugin_registry.py:372-384,1276-1310` 附近新增唯讀 `load_pack(data_dir, plugin_id, relative_path)`：只允許 `kind in {"skill-pack","model-pack"}`、路徑 confinement、JSON parse、大小上限、錯誤 fail closed；不執行任何代碼。
  2. `tools/new_work_production.build_director_plan:458-562` 接受 optional `content_style`；`stage_story:565-595`／`run_pipeline:2001-2019` 在 spec 無 `style` 時，經 `content.style-profiles` capability 取 plugin 預設 profile（`<data-dir>/plugins\content.ls5-core\versions\1.0.0\style\alu001-alley-crossing.json` 已是 DirectorPlan 相容欄位）；記錄 plugin/version/file SHA 到 plan evidence。
  3. 未安裝／停用 → 維持現行 spec.style／預設值並在 receipt 記 `content_source=none`；pack 格式不符 → fail closed（若顯式 `--require-content`）。
- **重用**：`plugin_registry`、`build_director_plan`、`director_bridge`（既有 schema 驗證）、`creative_binding`。
- **LOC**：約 80–120。
- **驗收**：`test_content_pack_style_applied_without_spec_style`；`test_content_pack_absent_keeps_current_defaults`；`test_invalid_content_pack_fails_closed`；`test_new_content_pack_needs_no_core_change`（以第二個 fixture pack 證明）；`test_content_pack_tamper_or_path_escape_rejected`。
- **風險**：影響 director plan 預設外觀 → 只有 spec 缺 style 才套用；以 receipt 可追溯；單 commit revert。

### 7.1 建議實作順序與理由

1. **S1 → S2**：先把「同類缺陷不再通過」變成程式與 verdict 的共同事實（最高工作單明文「先補 detection/recognition」）。
2. **S3**：把已安裝能力接上（ASR QC 就是第一個非宣告階段用途），同時把 catalog/manifest 身分統一，替後續 L0/L1 打地基。
3. **S4**：補「版本變更不沿用／品質證據可歸因」，這是第 17 節與 #7/#18 的最小交集。
4. **S5**：先做純資料 L0 plugin；成功後再談 L1 宣告式技能與更廣用途發掘。

---

## 8. 「不要建」清單（避免重複與第二核心）

1. **不要**建第二個製片核心、任務佇列、排程器、插件管理器、Studio 或知識庫管理層；沿用 `auto_producer`、`plugin_registry`、`capability_catalog`、`series_state`、`issue_knowledge_base`。
2. **不要**另建 QC／修復服務或第二套 verdict；擴充 `review_video_qc` 與 `auto_producer._default_qc`。
3. **不要**重新引入 ComfyUI、llama.cpp、voai；不要用 `local_vision_review` 的 llama.cpp 路徑當新作 QC（工作單明文禁止），也不要把 `llama.cpp`／`voai`／`comfy` plugin 重新啟用。
4. **不要**為本輪引進新模型依賴（torch／transformers／onnx／VLM 權重）或新的視覺模型；已安裝的 `asr.faster-whisper` 足夠做第一層辨識 gate，其他辨識待有授權的插件再談。
5. **不要**建通用 LLM planner／agent loop 來控制插件；先做規則化 capability 匹配＋隔離驗證＋效益紀錄。
6. **不要**建完整區域級缺陷定位／全片語意評分／角色一致性模型；先做「時間區間＋鏡頭＋可辨識性」與既有 pixel metrics 的組合。
7. **不要**新增平行 capability 清單或第二套 capability id；先統一 catalog↔manifest（S3）。
8. **不要**重做已完成的 A1（核准母帶再現）、A2（執行中 pause/cancel）、A3（鎖定衝突非致命）、D1–D8（前端缺陷）、deterministic-core P0-1/P1-2/P1-3；也不要重編碼或覆寫已核准母帶（`2e66c6dd…`、`9af48e78…`）。
9. **不要**把 test 數量、plugin 數量、HTTP 200、DONE 當驗收；以真實可播放母帶與可核對收據為準。
10. **不要**在本輪修改正式資料／DB／release／publish；本文件與後續切片都走隔離 run dir／tmp，正式採納由唯一整合者決定。

---

## 9. 稽核方法、實跑與限制

### 9.1 實跑（唯讀、隔離 TEMP，未寫正式資料）

```
cd <integrated-worktree>
$env:TEMP=<local-workspace>\core-autonomy-audit-tmp; $env:TMP=$env:TEMP
$env:LS5_RUNTIME_ROOT=<runtime-dir>
python -m pytest   tests/test_stage_plugin_contract.py tests/test_plugin_registry.py   tests/test_plugin_control_modes.py tests/test_plugin_dispatch.py   tests/test_voice_rate_fix.py tests/test_creative_ab.py -q
# 81 passed in 8.79s

python -m pytest   tests/test_auto_producer.py tests/test_issue_knowledge_base.py   tests/test_review_video_qc.py -q
# 28 passed in 50.13s
```

共 **109 passed**；未呼叫 provider、未生成媒體、未寫 `<data-dir>`。pytest 在未隔離 TEMP 時曾因 `pytest-current` 清理 PermissionError 以 exit 1 結束（測試本身全過），與 BACKEND-AUDIT-80 記錄的環境問題一致。

### 9.2 唯讀證據

- 正式 plugin state 與 manifests：`<data-dir>/plugins\state.json`、`versions\1.0.0\manifest.json`（asr/content/voice）。
- 正式／驗收收據：`<acceptance-workdir>\final-blender3-20261130\receipt.json`、`<acceptance-workdir>\alu-extra-bowl-20261129-232947\receipt.json`、`<voice-workdir>-rate-fix\formal\take1\receipt.json`、`<voice-workdir>-determinism\takes-20261130\run1\receipt.json`。
- 文件：`RESULT-voice-rate-fix.md`、`RESULT-music-bed.md`、`RESULT-final-master.md`、`development/VOICE-MUSIC-FINAL.md`、`development/VOICE-FORMAL-ACCEPTANCE.md`、`development/BUNDLED-PLUGIN-ACCEPTANCE.md`、`development/ACCEPTANCE-100-v214.md`、`<internal-docs>/RECONCILIATION-20261129.md`、`BACKEND-AUDIT-80.md`、`ANTI-SLOP-50.md`、`FOUR-TRACK-STATUS.md`。

### 9.3 限制（不得以本文件宣稱已達成）

- 未在乾淨 Windows／真實 GPU 長跑／雲端 provider 上驗收；`ACCEPTANCE-100-v214` 明列 dev-env 邊界。
- 未驗證正式排程的新一輪母帶（A1 再現決策仍在 owner）；未驗證語意／美學自動判斷（工具與資料都還沒建立）。
- 未做併發 live 測試、未做斷電／休眠真事件測試、未做 CJK／空格／長路徑端到端測試。
- 未證明 ASR 對所有聲線/語速的容錯；S1 的門檻需以真實 1.1.0／1.1.1 對照與更多 take 校正。
- 20 項缺口矩陣的 R/C/S 是「目前證據等級」，不是永久判定；實作 S1–S5 後應重跑同表。

---

## 10. 交付摘要

- **本輪產出**：本文件（docs-only）；未改程式、正式資料、DB、release、發布。
- **章節判定**：09 MISSING／10 PARTIAL／12 PARTIAL／15 PARTIAL／16 PARTIAL／17 PARTIAL。
- **20 缺口**：EXISTS 3／PARTIAL 13／MISSING 4；有真實證據 7 項（#1、#2、#3、#6、#8、#16、#18）。
- **最高真實缺陷**：voice 取樣率錯標造成 3× 慢、不可辨識母帶，仍通過 `ls5-delivery-verdict/1` 9/9；核心無輸出契約、無時長合理性、無辨識 gate，且已安裝 ASR 能力未接入。修正後新 valid 母帶 `b03b6f51…` 已存在，但辨識證據是管線外人工驗證；11 支舊錯標母帶已列作廢（保留原檔）。
- **Top 5**：S1 音訊契約＋sanity＋ASR gate（防同類缺陷）；S2 scheduled verdict 收斂；S3 capability 身分統一＋使用帳本；S4 版本感知重用＋品質證據歸因；S5 L0 content pack 載入與套用。
- **下一步**：若獲授權，按 S1→S2→S3→S4→S5 實作；每片都要有「舊 plugin 必失敗、新 plugin／新資料必通過」的真實對照，不以測試數或 HTTP 200 代替。
