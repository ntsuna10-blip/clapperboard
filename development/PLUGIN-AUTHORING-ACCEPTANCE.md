# PLUGIN-AUTHORING-ACCEPTANCE｜插件作者驗收：純資料創作包＋模型設定型插件

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`（分支 `<internal-branch>`）
- 基線：`7ba9bef`（clean；P1 capability catalog／P2 discovery／P3 effects／P4 content packs／P5
  plugin centre＋voice gate／S2 scheduled verdict 已落地）
- 實作 commit：`d44a8b0`（本文件接續的 docs commit）
- 範圍：development 插件生態對帳的「新增相容能力只需插件資料／模型設定，不必改核心」驗收；
  另加 manifest 生成媒體 output 契約（細節見 `RESULT-manifest-output-contract.md`）。
- 邊界：無正式資料（`<data-dir>`）寫入、無 release build／publish、無新依賴、無新管理層；
  所有安裝、A/B、回滾都在 `<local-workspace>\plugin-authoring\` 的隔離 registry 複本進行。

## 1. 結論

1. **純創作插件零程式碼**：新增 `content.night-market` 1.0.0（`skill-pack`、`permissions.exec=false`、
   無 `entry`、manifest `data.assets` 宣告 `style_profile` 與釘選 sha256）。它只宣告**既有**
   capability `content.style-profiles`；以既有 registry／plugin centre API 安裝到隔離 registry 後，
   正式 `tools/new_work_production.run_pipeline` 的 story／creative 路徑即產出不同的
   DirectorPlan 與 KEYFRAMES／CLIPS creative，並在收據與 `inputs/content_source.json` 留下完整
   provenance。明確的使用者／故事 style 仍然勝出且完全不讀資料包。零核心程式碼改動。
2. **模型設定型插件零新程式碼**：新增 `voice.voxcpm2-cpu` 1.1.1：adapter.py／worker.py 與既有
   `voice.voxcpm2` 1.1.1 **位元相同**（sha256 相同），manifest 只差身分欄位與 `settings` 預設
   （`device=cpu`、`timesteps=8` 對比 `cuda`／10）。既有 capability catalog／discovery 直接把它
   列為同一 capability 的候選，依既有 lock／priority／id 契約選中並記錄
   （`ls5-capability-resolution-v1`）；plugin centre API 顯示 compatible、settings_effective、
   install／rollback 收據。零新 capability、零核心選路改動。
3. **Manifest output 契約 additive**：manifest 可選 `output` 區塊（宣告 required／sample_rate／
   rate／channels／format／samples／sha256）在安裝時驗證媒體語意，reply 由既有
   `plugin_registry.run` 驗證，生成檔案由 output-sanity gate 驗證（44100 Hz fixture 對
   declared 48000 → hard fail）。沒有 `output` 的舊 manifest 與 baseline `7ba9bef` 的 gate 輸出
   **逐位元相同**（committed golden 比對）。`voice.voxcpm2` 1.1.1 staging manifest 已宣告
   48000 Hz、單聲道、WAV。

## 2. 核心零改動的邊界

**新增能力來自插件包與 manifest 宣告，不是核心註冊表**：

| 需求 | 做法 | 核心是否新增 capability／stage／kind |
|---|---|---|
| 新風格／導演創作資產 | 新 `skill-pack` 資料包宣告既有 `content.style-profiles` | 否（capability catalog 未改） |
| 同一語音能力的另一個模型設定 provider | 新 `capability-adapter` manifest 宣告既有 `voice.voxcpm2_local` | 否（stage 表、resolver、dispatch 選路未改） |
| 生成媒體速率契約 | manifest 選填 `output`＋既有 gate 的契約檢查 | 否（無新 kind／capability；schema additive） |

本切片對 `production\`／`tools\` 的程式改動只有三處，全部是契約接線而非能力新增：

- `production/plugin_registry.py`：安裝時驗證 `output` 的媒體語意（欄位型別／enum／
  sample_rate 與 rate 一致）；rollback 還原目標版本的 manifest（見 §5）。
- `production/output_sanity.py`：gate 在 `output` 存在時，以宣告的 sample_rate／rate enum 比對
  回覆與 WAV header、channels enum 比對 WAV 聲道、format enum 比對容器，並在證據
  `manifest.declared` 記錄宣告；不存在時路徑完全不變。
- `tools/new_work_production.py`：gate 的重建回覆多帶 `wav` 路徑（供 required 驗證）；禁止核心
  fallback 的 callback 接受 stage 與 capability 兩種呼叫簽名（見 §5）。

**未改動**：`production/capability_catalog.py`、`production/plugin_dispatch.py`、
`production/plugin_host.py`、`production/creative_binding.py`、`production/director_bridge.py`、
`tools/new_work_production.py` 的 stage 表／內容消費路徑、`web/*`、任何 delivery verdict。
P0 正式 installed registry 沒有被安裝任何本切片插件。

## 3. 純資料創作包：content.night-market 1.0.0

檔案（committed，`plugins-work/content-night-market-v1.0/`）：

- `manifest.json`：`schema=ls5-plugin/1`、`kind=skill-pack`、`permissions.exec=false`、無 `entry`、
  `capabilities=["content.style-profiles"]`、`settings.style.enum=["night-market-neon"]`、
  `data.assets[0]={path: style/night-market-neon.json, role: style_profile,
  schema: ls5-style-profile/1, selector: night-market-neon, sha256: ac132014…}`。
- `style/night-market-neon.json`（1546 B）：新的夜市霓虹雨棚風格（lens 24/40/75、moves
  locked/handheld-drift/neon-wipe、kelvin 2700–7200、cut 900–3600 ms、framing／燈位／palette／
  edit／performance／sound 全部不同於 `content.ls5-core` 的角色一巷弄風格）。

安裝／生效（隔離 registry，全在 `.local`）：

```python
from production import plugin_registry
data = <isolated data dir with plugins/ copied from <data-dir>/plugins>
plugin_registry.install(data, "plugins-work/content-night-market-v1.0")   # existing install API
plugin_registry.control(data, "content.night-market", priority=10)        # existing control API
```

解析 provenance（`plugin_registry.resolve_content`）：

- status `resolved`、plugin `content.night-market` 1.0.0、kind `skill-pack`、license GPL-3.0-only
- asset `style/night-market-neon.json`、schema `ls5-style-profile/1`、selector `night-market-neon`
- asset sha256 `ac1320149c189dfdfe9512199a89906d467680963b3a2977421035eda9bb38ae`（與
  manifest 釘選及檔案實算一致）
- canoncial digest `b7559d40b4a115b8920e478b9b59072c046557507fd920e2380aca477152c069`
- manifest sha256 `7175272273f746995443abfcc9557479fbf419e7575fd629416d5916b8c24500`

正式 creative 路徑 A/B/C（同一無 style 故事 spec；真 `run_pipeline`／stage machine／FFmpeg；
媒體 adapter 用 repo 既有 fake adapter，理由同 P4：不重跑 GPU 生成）：

| 項目 | A：新包 enabled（priority 10） | B：新包 disabled | C：explicit story style（新包 enabled） |
|---|---|---|---|
| `content_source.source` | `plugin` content.night-market 1.0.0 | `plugin` content.ls5-core 1.0.0 | `story_spec`（reason：explicit style always wins） |
| DirectorPlan style id | `night-market-neon` | `alu001-alley-crossing` | `new-work-rainy-warm` |
| DirectorPlan sha256 | `2e7986e0…` | `306b32a8…` | 使用者 style 版本 |
| KEYFRAMES creative sha256 | `fb76c4c9…` | `4328f859…` | 使用者 style 版本 |
| CLIPS creative sha256 | `592a844a…` | `99d30fc8…` | 使用者 style 版本 |
| creative A/B verdict | KEYFRAMES effective、CLIPS ineffective（fake adapter 不消費 creative，如實記錄） | 同左 | 同左 |
| run ok／master sha256 | true／`63cc6523…` | true／`63cc6523…` | true／同左 |
| `inputs/content_source.json` | 存在且等於收據 block | —（無 marker） | —（無 marker） |
| shot duration constraint | `content_pack`、cut_ms 900–3600 | `content_pack`、cut_ms 1500–5000 | `story_spec` |

A 與 B 的 DirectorPlan／KEYFRAMES／CLIPS creative 不同，且 A 的 plan style 就是新包內容；C 即使
新包 enabled 仍使用使用者 style，且不產生 content pack marker。這證明「新創作能力＝插件資料」，
不是核心多了一條風格分支。

install／rollback（既有 plugin centre API）：安裝 1.0.1 後 `rollback` 回 1.0.0，回滾後
`resolve_content` 仍回 1.0.0 且 asset sha256 不變。

## 4. 模型設定型插件：voice.voxcpm2-cpu 1.1.1

檔案（committed，`plugins-work/voice-voxcpm2-cpu-v1.1.1/`）：只有 `manifest.json` 與
`README.md`，**沒有任何 .py**。安裝套件由證據腳本以位元複本即時組成：

- `adapter.py` source sha256 = package sha256 = `13e53a16…`
- `worker.py` source sha256 = package sha256 = `568d96ae…`
- manifest 與 `voice.voxcpm2` 1.1.1 的差異鍵只有 `id`／`name`／`source`／`i18n`／`settings`；
  settings 預設 `device=cpu`、`timesteps=8`（原 `cuda`／10），其餘（含 output 契約）完全相同。

capability catalog／discovery（隔離 registry 同時安裝原插件與變體）：

- `capability_catalog.discover(data, capability_ids=["voice.voxcpm2_local"])`：
  considered＝2 個 eligible 候選；selected＝`voice.voxcpm2-cpu` 1.1.1（priority 1、
  reason「highest configured priority 1 for capability voice.voxcpm2_local」）；
  fallback_chain＝`[voice.voxcpm2-cpu, voice.voxcpm2]`。
- `capability_catalog.capability_resolution_record` 回 `ls5-capability-resolution-v1`，
  `discovery_schema=ls5-capability-discovery-v1`，selected／considered／fallback_chain 與
  discovery 一致（可放收據的形狀）。
- `plugin_usage(["voice.voxcpm2_local"])`：catalog 已知、status formal、roles `voice`、
  生產 stage `AUDIO_PREP`、adaptive stage `local:voice`、retired false。

plugin centre API 記錄（`plugin_registry.list_plugins`）：

| id | version | enabled | priority | settings_effective | compatibility |
|---|---|---|---|---|---|
| voice.voxcpm2 | 1.1.1 | true | 0 | device=cuda、timesteps=10 | compatible |
| voice.voxcpm2-cpu | 1.1.1 | true | 1 | device=cpu、timesteps=8 | compatible |

install／rollback 收據：`{plugin: voice.voxcpm2-cpu, version: 1.1.1, previous: null,
enabled: true}`；升級 1.1.2 後 rollback 回 `{version: 1.1.1, previous: 1.1.2}`，回滾後
`installed_manifest` 的 output 契約與 1.1.1 相同。

**沒有**把它安裝進正式 `<data-dir>`；P0 的 `AUDIO_PREP→voice.voxcpm2` 身分契約因此不受影響。
真實 adapter 執行（GPU TTS）未在本切片呼叫，符合「不下載模型、不呼叫付費 API」邊界。

## 5. Manifest 生成媒體 output 契約

摘要：manifest 可選 `output`（JSON-Schema 子集＋媒體語意），安裝時驗證、dispatch／registry.run
驗回覆、output-sanity gate 驗生成檔案；沒有宣告時與 baseline 逐位元相同。完整契約、fixture
mismatch、加性證明與測試見 `RESULT-manifest-output-contract.md`。

驗收過程另外發現並修正兩個既有接線缺陷（都屬同一契約）：

1. `plugin_registry.rollback` 只交換 `current/previous`，state 的 manifest 仍停在回滾前版本。
   對資料包會讓 `resolve_content` 的 manifest 身分檢查 fail closed（本切片的 install/rollback
   驗收直接踩到）；對 adapter 會讓回滾後 settings／capabilities 與實際版本不一致。現改為在
   狀態變更前讀取目標版本目錄的 manifest 並驗身分，失敗即不改 state。
2. capability 模式的 forbidden-core fallback 以無參數呼叫，但 `new-work` 的
   `_fallback_forbidden` 回傳的 callback 需要 `(job, data_dir)`；當插件回覆違反 output 契約
   （dispatch 在 host 前就拒絕）時會變成 masked timeout。現改為兩種呼叫簽名都回同一個明確
   `AUDIO_PREP must run through its installed plugin` 錯誤（新增回歸測試）。

## 6. 測試與靜態檢查（本工作樹實測）

全部以 `python -m pytest ... --basetemp .pytest-tmp\...` 執行：

| 集合 | 結果 |
|---|---|
| 新增 `tests/test_manifest_output_contract.py`（12 案：manifest 宣告、舊 manifest、install 驗證、gate 讀 installed manifest、mismatch／channels／required、baseline golden） | **12 passed** |
| 新增 `tests/test_plugin_authoring_packs.py`（6 案：資料包-only／digest／install+resolve provenance／DirectorPlan+creative／explicit style wins／模型設定變體＋discovery＋install/rollback） | **6 passed** |
| `tests/test_new_work_production.py` 新增 3 個 pipeline 契約案（installed contract 到達 gate、檔案違反契約 fail closed、回覆違反契約的明確拒絕）；含既有 34 案 | **37 passed** |
| 插件／能力／內容包／creative 回歸 24 檔（plugin registry／host／dispatch／run／combo／compat／deploy／deps／install_tx／control modes／recommend／reliability／effectiveness／centre／stage contract／capability identity／discovery／content-pack consumer／creative binding／provider…） | **300 passed**（46.1s） |
| new-work＋output sanity＋voice 回歸（`test_new_work_production`／`test_output_sanity_gate`／`test_voice_rate_fix`／`test_voice_determinism`／`test_dialogue_window`） | **103 passed**（40.3s） |
| `ruff check`（本切片 4 個程式檔＋3 個測試檔） | All checks passed |

## 7. 證據位置與重現（本機，不進 repo）

- 彙總：`<local-workspace>\plugin-authoring\acceptance-summary.json`（schema
  `ls5-plugin-authoring-acceptance/1`；含三個任務的全部收據／digests／settings／discovery／gate
  findings 與每個任務前後的正式 registry state sha256）。
- 隔離 registry：`<local-workspace>\plugin-authoring\registries\task{1,2,3}\plugins\`（各為
  `<data-dir>/plugins` 的複本；正式來源零寫入）。
- A/B/C run dirs：`<local-workspace>\plugin-authoring\task1\runs\{with-pack,without-pack,explicit-style}\`
  （receipt、director plan、creative evidence 均在內）。
- 模型設定套件：`<local-workspace>\plugin-authoring\task2\package\voice-voxcpm2-cpu\`。
- 契約 fixture 與 baseline 比對：`<local-workspace>\plugin-authoring\task3\`。
- 重現（worktree 根目錄）：

      $env:PYTHONUTF8='1'
      python -X utf8 <local-workspace>\plugin-authoring\run_evidence.py

  正式資料只讀：證據腳本在每個任務前後比對 `<data-dir>/plugins\state.json` sha256；本切片
  執行期間皆無變化。執行時段曾觀察到**另一個本機程序**更新正式 registry 的 ASR
  `last_outcome`／`updated_at`（非本切片；本切片所有 data dir 都在 `.local`，且每次任務的
  before／after sha 相同），已在 summary 的 `formal_registry` 與 `wrote_formal_registry` 分開記錄。

## 8. 邊界與殘留

1. **內容語意不判定**：夜市霓虹風格是否適合某支片、是否更好看，不在本驗收；A/B 證明的是
   「資料包→契約→DirectorPlan／creative→收據可追溯」與輸出改變。CLIPS 的 fake adapter 不消費
   creative，verdict ineffective 如實記錄。
2. **模型設定插件未執行真實 TTS**：只驗 install／discovery／settings／receipt／rollback；
   CPU 8 步與 cuda 10 步的實際音訊差異未在本切片量測（不下載模型、不重跑 GPU）。
3. **模型設定插件未進正式 registry**：P0 stage 身分不變；若未來要正式啟用第二 provider，需
   正式安裝並決定 priority／lock（屬資料變更，不在本次邊界）。
4. **output 契約只涵蓋 WAV／audio 可量測欄位**：gate 目前只量測 WAV；channels／format 的檢查
   以「實際 WAV 容器」為 actual，其他容器（例如未來非 WAV 輸出）需先擴充量測再宣告。
5. **rate 宣告的合法範圍**：安裝驗證 `OUTPUT_RATE_RANGE=(1000, 1_000_000)`、
   `OUTPUT_CHANNELS_RANGE=(1, 64)`；宣告範圍內的具體值仍以 enum 精確釘選。
6. 正式資料、發布、release build、新依賴皆未變動；本切片只有本地 registry 複本與 `.local`
   證據。
