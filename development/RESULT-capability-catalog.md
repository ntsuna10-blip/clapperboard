# RESULT-capability-catalog｜P1 能力身分表收斂＋退役閘門

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`
- 基線：`ced16b4`（P1 稽核基線）＋ `df5f5d3`（S1 voice sanity gate，本切片不動其邏輯）
- 範圍：`development/PLUGIN-ECOSYSTEM-RECONCILIATION.md` §4 P1；與 `development/CORE-AUTONOMY-RECONCILIATION.md` S3 第 1–2 點合流（本次只做身分／解析／退役閘門，不做 P2 用途發掘）
- 邊界：沒有正式資料寫入、沒有 release build／publish、沒有 UI 重設計、沒有新依賴；未改 delivery verdict 與 voice sanity gate。

## 1. 結論

三張硬編碼 stage 表與兩套能力詞彙收斂到 `production/capability_catalog.py` 一層：stage→capability 由 catalog 的 `STAGE_CAPABILITIES`／`ADAPTIVE_STAGE_CAPABILITIES` 供應，capability→可選插件由唯讀 resolver（`resolve_capability`／`resolve_stage`）解析，並回傳 considered／skipped／resolved 結構化證據。退役（retired）與不相容（incompatible）能力／插件在 install、select、recommend、adaptive plan 都被拒絕或過濾並附明確原因；onboarding／adaptive 推薦不再出現 ComfyUI／VOAI／llama.cpp 元件。P0 正式三個插件（voice.voxcpm2／npr.illustration／blender.npr-scene）的解析身分與版本不變。

## 2. 變更

### 2.1 單一能力身分層（production/capability_catalog.py，+500 行）

- 新增 stage 表（唯一來源）：
  - `STAGE_CAPABILITIES`：AUDIO_PREP／KEYFRAMES／CLIPS → capability＋預期 plugin；`auto_dispatch` 標記 auto_producer 的插件階段，`required` 標記 new-work P0 fail-closed 插件。
  - `ADAPTIVE_STAGE_CAPABILITIES`（local／cloud）：`capabilities` 只放目前有效能力，`replaces` 記錄 P1 前使用、現已退役的 id（gen.comfy_flux3_image、gen.comfy_fasth3_video、vision.gemma4_e4b_local、cloud.comfy_cloud、cloud.voai_tts），供「此階段沒有未退役能力」的明確原因。
- 新增能力身分資料：`CAPABILITY_ALIASES`（`asr.faster_whisper`→`asr.faster_whisper_local`；`gen.comfy_h3_video`→`gen.comfy_fasth3_video`）、`RETIRED_PLUGIN_IDS`（engine.comfyui、assistant.llama-cpp）；條目新增 additive 的 direction／inputs／outputs／core_min／plugin 欄位（舊 46 筆格式不動，`ls5-capability-catalog-v1` schema 不變）。
- 清冊由 46 筆增為 52 筆：新增插件能力 4 筆（gen.npr_illustration、gen.blender_animation、content.style-profiles、agent.external_cli，source 指向插件）與退役引擎 2 筆（engine.comfyui、assistant.local_llm，status=retired）。
- 新增唯讀 API：`canonical_id`、`status_of`、`retirement_reason`、`plugin_retirement_reason`、`identity`、`resolve_capability`、`resolve_stage`；解析結果 schema 為 `ls5-capability-resolution-v1`（選項順序沿用 registry：locked → priority → id；相容性用既有 `plugin_registry.check_compatibility`）。

### 2.2 三張表改走 catalog（P0 行為不變）

- `production/auto_producer.py`：`PLUGIN_STAGE_CAPABILITIES = capability_catalog.auto_stage_capabilities()`；`_plugin_stage_resolution` 走 `resolve_stage`（含 expected_plugin 身分比對），`_plugin_stage_capability` 保留舊簽名；stage_plugin 與 fallback 收據新增 resolver 證據；dispatch 選到的 plugin 若與解析結果不同即 fallback 一次，不猜測產物來源。
- `tools/new_work_production.py`：`STAGE_PLUGINS`／`REQUIRED_PLUGINS`／`VOICE_CAPABILITY`／`VOICE_PLUGIN` 由 catalog 推導（仍要求 resolved plugin id == P0 預期 id，fail-closed 不變）；`plugin_evidence` 每列新增 resolver 證據與 `resolver_schema`，stage 記錄（evidence/stages.json）新增 resolver，正式 receipt 因而留有 considered／skipped／resolved。
- `production/adaptive_deploy.py`：刪除兩張 hard-code stage 表，改為 `adaptive_capability_map`；階段無未退役能力時輸出 `capability_unavailable` setup 記錄（原因含 retired 原 id），不再把 ComfyUI／VOAI 放回 plan；插件型能力改用「插件中心安裝」setup 步驟，不再假裝需要模型下載。
- `production/plugin_registry.py`：新增 `select_candidates`（含 disabled，供 resolver 記錄 skip 原因）；`select_plugin` 對 retired capability 以 PluginError 明確拒絕、對 retired plugin id 過濾；manifest 驗證對 retired plugin／capability 直接拒絕（install／deploy／update／index／url 同一入口）；`plugin_entries` 對舊 state 內已安裝退役插件標 status=retired 並附原因（舊 run／receipt 仍可讀）；`validate_for_distribution` 把退役包回報為 problem 而非例外。
- `production/plugin_dispatch.py`：retired capability 被 registry 拒時仍回 core 一次並記 fallback_reason（不讓舊 stage 表或舊收據弄崩 job）。

### 2.3 退役元件清理

- `production/plugin_recommend.py`：新增 retired gate（plugin id、provides 能力、deps 依賴任一 retired 即排除並附原因；gap 直接回退役原因）。
- `production/plugin_recommendations.json`：移除 engine.comfyui（5 個 bundle）、assistant.llama-cpp（2 個）、cloud.comfy_cloud、gen.comfy_fasth3_video、vision.gemma4_e4b_local 等 retired 引用；刪除已無有效替代的 local-assistant bundle（13 bundles，version 2026.12.02）。
- onboarding 經 adaptive_deploy 薄呼叫，因此推薦／下載清單同步乾淨；未改 UI 與教程文字（教程中「不需要 ComfyUI」屬說明非推薦）。

### 2.4 測試

- `tests/test_plugin_combo.py`：修正契約漂移，改用現行 `gen.npr_illustration`／`gen.blender_animation`，假 adapter 回傳真實 stage artifact 形狀，並斷言 resolver 證據；未回退契約。
- 新增 `tests/test_capability_identity.py`（14 案）：stage 表單一來源、bundle/stage capability 全部在清冊或 alias、alias 正規化、退役 install 拒絕（能力與插件 id 各組）、舊安裝可讀但不可選、resolver considered/skipped/priority/lock、P0 三插件身分一致、retired resolver/dispatch 回退。
- 更新 `test_plugin_recommend.py`（13 bundles、退役 bundle／依賴／direct capability 測試）、`test_adaptive_deploy.py`（local ready、cloud video/voice capability_unavailable、hybrid 影片不再走退役雲端、plan 0 個 retired id）、`test_engine_comfyui_plugin.py`／`test_local_assistant_plugin.py`（退役後不可安裝／不可選，但舊安裝仍可讀可跑）、`test_new_work_production.py`（receipt resolver_schema、每列 considered/skipped/resolved、stage resolver）。

## 3. 驗收證據

全部以本工作樹 `python -m pytest ...`（`--basetemp` 限於工作樹 `.pytest-tmp`）實測：

| 集合 | 結果 |
|---|---|
| 稽核選定插件契約 15 檔（14 個 `test_plugin*` ＋ `test_stage_plugin_contract`） | **178 passed**（基線 177 collected：176 pass／1 fail；本次修正 combo 漂移＋新增 1 案，全綠） |
| 全部 `test_plugin*.py`（15 檔）＋ stage contract | **185 passed** |
| 插件／能力清冊／adaptive／onboarding／encyclopedia 廣域 | **256 passed** |
| new-work＋creative A/B＋S1 output sanity gate＋capability identity | **74 passed** |
| 其中 formal new-work e2e（含 resolver 斷言） | **31 passed** |

- P0 身分不變（測試層）：`test_p0_stage_identity_resolves_the_same_plugins` 以現行 registry 解析 KEYFRAMES→npr.illustration（gen.npr_illustration）、CLIPS→blender.npr-scene（gen.blender_animation）、AUDIO_PREP→voice.voxcpm2（voice.voxcpm2_local），與 `auto_producer._plugin_stage_capability` 及 receipt 版本一致；`test_stage_plugin_contract` 原有 13+ 案全過。
- 退役閘門（測試層）：retired capability／plugin id install 皆 PluginError（明確「已退役」原因）；舊安裝可讀但 select／resolve 拒絕；recommend 對 retired plugin／capability／dependency 皆排除；adaptive plan 0 個 retired id。
- 舊收據可讀：以 `<voice-workdir>-music-final\take2`（HEAD 92f8ae0 真實 run、ok=true）的 plugin registry 唯讀解析，3 個 required 插件版本與 receipt 完全相同、3 個 stage matches_expected=true；舊 registry 內 engine.comfyui／assistant.llama-cpp 仍可讀但被退役政策排除。
- 未完成的重型整合測試：`test_studio.py`／`test_fullstack_studio.py` 在與 voice-sanity-gate 真實產片同時執行時超過 15 分鐘未完成（非本切片必要證據），已停止該次連線測試，未留下 studio server 程序；插件 API 契約由插件契約套件與 `test_adaptive_deploy` 覆蓋。

## 4. P0 身分與真實 run 證據

- 真實 formal new-work run 重用：`<voice-workdir>-music-final\take2`（receipt ok=true）。以本切片 resolver 唯讀解析該 run 的 plugin registry：
  - required 3 插件（voice.voxcpm2、npr.illustration、blender.npr-scene）resolver 版本與 receipt 版本完全相同（3/3 true）；
  - AUDIO_PREP／KEYFRAMES／CLIPS 的 resolved plugin 與 P0 預期 id 一致（matches_expected 3/3 true）；
  - 該 run 的舊 registry 內 engine.comfyui、assistant.llama-cpp 仍可讀，但被 resolver 依退役政策排除。
  - 證據：`<local-workspace>\p1-capability-catalog\take2-identity.json`
- 新跑一次 formal new-work（pytest harness：真 FFmpeg、真 plugin host、假 adapter 輸出；`test_full_pipeline_runs_formal` 產生的 receipt）：`receipt.plugins.resolver_schema=ls5-capability-resolution-v1`、3 個 required 列均有 considered/skipped/resolved 且 matches_expected true、KEYFRAMES／CLIPS stage 記錄含 resolver。
  - 證據：`<local-workspace>\p1-capability-catalog\new-work-receipt.json`

## 5. 殘留（後續切片）

- P2 用途發掘（多候選、role 推導、discovery flag）未做；本次 resolver 已提供 considered/skipped 結構供 P2 使用。
- P3 效益歸因、P4 L0/L1 資料插件 consumer、P5 插件中心 UI 未做。
- local 高品質模式目前無有效 vision 能力、cloud video／voice 無有效替代能力，adaptive plan 會如實回報 `capability_unavailable` setup（`setup_required`），待新能力或 P2/P4 補上。
- 未做正式資料寫入、release、發布；舊 state 中退役插件保留原檔與紀錄。
- `production/capability_catalog` 的 web 文件（`web/capabilities.json`）已重新產生，包含新增 6 筆與退役標記；encyclopedia 讀同一份清冊。
