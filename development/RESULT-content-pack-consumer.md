# RESULT-content-pack-consumer｜P4 L0/L1 內容包載入器＋content.ls5-core 生效

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`（分支 `<internal-branch>`）
- 基線：`8430d77`（P1 `ab85217`／P2 `2e897ff`／P3 `8430d77`＋`d794e72`／S1 `df5f5d3`＋`97f34ce`／S2 `1804f47` 已落地）。本切片在其之上。
- 範圍：`development/PLUGIN-ECOSYSTEM-RECONCILIATION.md` §4 P4；與 `development/CORE-AUTONOMY-RECONCILIATION.md` S5 合流（以 S5 為主實作，P4 的 data manifest 契約作為驗證細節）。
- 性質：唯讀 L0/L1 宣告式資料載入器＋一個真正 consumer；沒有新 plugin kind／level 欄位／DB／表／服務／依賴，也沒有第二個知識庫。
- 邊界：正式資料 `<data-dir>` 只讀（state／manifest／style 檔均未寫入）；沒有 release／publish；沒有改 delivery verdict、四軌判定、S1 voice sanity gate、S2 排程母帶或 plugin host。
- 並行註記：同一 worktree 的 P5 plugin-centre 切片先完成 `a9aea59`（registry 相容性／用途 hunks）與 `0d06756`（UI／locale／測試），本切片 commit 在 `0d06756` 之上；registry 同檔的 content-pack hunks 以 filtered patch 只 stage 本切片 5 個 hunks，commit 未含 P5 內容（見 §6）。

## 1. 結論

`content.ls5-core`（skill-pack、`content.style-profiles`、1.0.0）現在有 core consumer，且在真實 new-work 路徑生效：

1. **唯讀載入契約**：`production/plugin_registry.py` 新增 L0/L1 資料包讀取層。manifest 可選 `data.assets`（role／media_type／schema／selector／sha256），資產只能是包內相對 `.json`；`data_assets()` 盤點、`load_pack()` 單檔讀取、`resolve_content()` 依 role 解析。選路沿用既有 registry 契約（鎖定→priority→plugin id）；停用／退役／不相容／可執行插件被跳過並附原因；已選中包的 license、installed 版本與 manifest 身分、宣告 digest、role schema 任一不符即 `ContentPackError` fail closed（找不到內容則是 consumer no-op）。不新增 kind／level；資料性以既有 `permissions.exec=false`＋無 entry 表達。
2. **同一 creative 路徑生效**：`tools/new_work_production.stage_story` 在故事 spec **沒有** `style` 時，以 capability `content.style-profiles`、role `style_profile` 取得內容，交給既有的 `build_director_plan`→`DirectorPlan`→`creative_binding` 管線；KEYFRAMES／CLIPS 的 `params.creative` 因此帶入資料包的 framing／lighting／palette／sound 等值。明確的使用者／故事 style（含 series reuse）永遠優先，且此時完全不讀資料包。來源寫入 `<run>/inputs/content_source.json` 與收據 top-level `content_source`（schema `ls5-content-source/1`：plugin／version／asset／sha256／canonical digest／manifest_sha256／license／selector）；沒有套用資料包時 director plan 與 creative request 與原本位元相同，收據記 `source: none` 並附 skipped 原因。
3. **真實 A/B**：同一份無 style 的故事 spec，A 以正式 `<data-dir>/plugins`（content.ls5-core enabled）bootstrap、B 同 registry 但該包 disabled，各跑一次正式 new-work 管線（真 plugin host／真 stage machine／真 FFmpeg，媒體 adapter 沿用 repo 既有 fake adapter）。A 的 `content_source` 為 `plugin content.ls5-core@1.0.0`、style 檔 sha256 `2fc3ae65…`（與包內 README 記載一致）、canonical digest `3d6a51b6…`；A/B 的 director plan style 與 KEYFRAMES／CLIPS creative digest 皆不同（framing／lighting／palette／sound token 差異），兩次 `ok=true`、`creative_ab.KEYFRAMES.effective=true`。詳細見 §4。

內容語意（風格好不好、值該不該是這些）不在本切片判定；本切片只證明「資料包→契約驗證→DirectorPlan／creative_binding→stage request→收據可追溯」的接線。

## 2. 變更

### 2.1 唯讀 L0/L1 載入契約（production/plugin_registry.py）

- 新增 `DATA_KINDS`（skill-pack／workflow-template／model-pack／ui-pack）、`CONTENT_SCHEMA=ls5-content-pack/1`、`MAX_CONTENT_ASSET_BYTES=256 KiB`、role 註冊表 `CONTENT_ROLES`（目前 `style_profile` → schema `ls5-style-profile/1`，capability `content.style-profiles`）、`CONTENT_ROLE_PATHS`（shipped `style/<selector>.json` 相容佈局）。
- `validate_content_data()`：`data.assets[]` 結構驗證（未知鍵、絕對路徑／`..`／非 `.json`、非法 role／selector／sha256、重複 role+selector 全拒），並在 `validate_manifest()` 內 additive 正規化；沒有 `data` 區塊的既有 manifest 不受影響。
- `data_assets(data_dir, capability?)`：唯讀盤點資料包（id／version／kind／license／enabled／capabilities／declared assets＋exists／可解析的 role assets／effective settings／compatibility）。
- `load_pack(data_dir, plugin_id, relative_path, version?)`：資料性（kind、`permissions.exec=false`、無 entry）、license allowlist、installed 版本目錄與 manifest 身分（與 state.json 比對，tamper 即拒）、路徑 confinement、存在性、大小上限、JSON object；回傳檔案 sha256＋manifest sha256＋payload。
- `resolve_content(data_dir, capability, role, selector?)`：沿用 `select_candidates` 順序；disabled／退役 plugin／retired capability／非資料 kind／不相容（`check_compatibility`）皆跳過並記原因；選中後驗 license、版本一致性、宣告 digest、role schema（`director_bridge.StyleProfile`），回傳 `ls5-content-pack/1`（status resolved|none、provenance、canonical `content_digest`、considered／skipped／reasons、結構化 `data`）。不回傳 raw 文件；不 import 插件碼。
- `ContentPackError(PluginError)`：eligible 但不可用的 fail-closed 例外；內容缺席不是錯誤。

### 2.2 new-work creative 接線（tools/new_work_production.py）

- `CONTENT_CAPABILITY`／`CONTENT_ROLE_STYLE`／`CONTENT_SOURCE_SCHEMA`／`CONTENT_SOURCE_RELATIVE` 常數。
- `content_data_dir(run_dir, source)`: run dir 已 bootstrap 則用 run dir，否則用唯讀正式 plugin source（`DEFAULT_PLUGINS_FROM.parent`；與 bootstrap 之後的 byte-identical 複本一致）；顯式 `--content-from` 可指向 data dir 或 plugins root，無 registry 則 fail closed。
- `resolve_content_style()`、`content_source_block()`：解析並組 provenance；`PluginError` 轉 `NewWorkError(CONTENT_PACK_INVALID)`。
- `build_director_plan(spec, content_style=None)`：只有在 spec 無 style 時使用內容包 style；後續欄位映射不變。
- `stage_story(..., content_from=None, require_content=False)`：無 style 時解析內容包、套入同一 DirectorPlan；`require_content` 無內容即 `CONTENT_REQUIRED` fail closed；只在實際套用時寫 `inputs/content_source.json`，重新 stage 且無套用時會清掉舊 marker；回傳 `content_source`。
- `run_pipeline(..., content_from=None, require_content=False)`：轉發到 `stage_story`，receipt 新增 top-level `content_source`（外部已 stage 的 run dir 會讀 staged marker，沒有 marker 則如實記 story_spec／none 及原因）。
- CLI：`story`／`run` 都新增 `--content-from`、`--require-content`。
- `tools/daily_production.py`：`plugins_from` 有值時傳給 `stage_story(content_from=...)`，讓每日正式路徑的內容包來源與稍後 bootstrap 的 registry 一致。
- `tests/test_creative_provider.py`：更新既有 stage_story monkeypatch stub 接受新增 keyword（行為不變）。

### 2.3 契約文件（development/PLUGIN_SDK.md）

- 新增 §8「L0/L1 資料型內容插件（免程式碼）」：`data` 區塊格式、`data_assets`／`load_pack`／`resolve_content` API、fail-closed vs no-op 策略、目前 consumer 與 provenance、shipped 佈局向後相容。

### 2.4 測試（tests/test_content_pack_consumer.py）

23 案：loader digest mismatch／schema invalid／license 非 allowlist／manifest version tamper／version 目錄缺失／install 期 path escape 與未知鍵／`load_pack` confinement＋size bound／可執行插件不得當內容／disabled 過濾／incompatible 過濾／retired capability 過濾／role-capability 配對／無 role 內容 no-op／第二個資料包以 priority 取代（核心零修改）／no-pack 與 disabled-pack 的 director plan bytes 相同（並等於舊 `build_director_plan` 輸出）／pack style 進入 plan 與 KEYFRAMES／CLIPS creative／顯式 story style 勝出且不讀壞掉的包／`require_content` fail closed／壞包 fail closed／re-stage 清除 stale marker；另有 2 個 end-to-end 案：fake adapter A/B＋receipt provenance（真 plugin host／FFmpeg），以及真安裝 `content.ls5-core` 的 style／digest 證據（主機無安裝則 skip）。

## 3. 驗收（本工作樹實測）

全部以 `python -m pytest ... --basetemp .pytest-tmp\...` 在本工作樹執行。

| 集合 | 結果 |
|---|---|
| 新增 `tests/test_content_pack_consumer.py`（23 案：loader / 過濾 / 顯式 style 優先 / no-op 位元相同 / require_content / re-stage / fake-adapter A/B / 真實包 style＋digest） | **23 passed**（10.3s） |
| 本切片相關回歸 26 檔（plugin registry／host／host-caps／dispatch／run／combo／compat／deps／deploy／deps-deploy／install-tx／control-modes／control-modes-api／recommend／reliability／stage-contract／capability identity／discovery／plugin-effectiveness／creative-binding／creative-ab／new-work／creative-provider／daily-production／series-continuity／content-pack） | **325 passed**（81.26s） |
| commit 後最終驗證 9 檔（content-pack／plugin-centre／plugin registry／capability identity／creative binding／creative provider／daily production／new-work／plugin effectiveness） | **139 passed**（65.19s） |
| 真實 A/B（本機、隔離 `.local`、真 plugin host／FFmpeg、正式 registry 唯讀複本） | 兩次 run 皆 `ok=true`、`COMPLETED`（見 §4） |


- `ruff check`（本切片 5 個 py 檔）：All checks passed。

## 4. 真實 A/B 證據

證據目錄（本機、未提交）：`<local-workspace>\content-pack-consumer\ab\`；腳本 `<local-workspace>/content-pack-consumer/run_evidence.py`（只複製正式 registry 到 `.local` 下、只讀 `<data-dir>`；正式資料零寫入）。

- 正式包唯讀解析（`ab-summary.json.real_pack_resolution`）：plugin `content.ls5-core` 1.0.0、license `GPL-3.0-only`、asset `style/alu001-alley-crossing.json`、schema `ls5-style-profile/1`、sha256 `2fc3ae65970806a6948226d32bf2186e0ca22d98d587cfd377f47add6ab0290e`（與包內 README 表一致）、canonical digest `3d6a51b60a9c1a1dff74b910d26f2b7c3a4bc2bd3f56f479fb76b2baf405bd8d`、manifest sha256 `1bacd75b3e9194eccd0a95ef2b659b4d9c854135848932a57c170de7b882ea4b`。
- A/B 設定：同一 `ls5-new-work-story/1` spec（無 `style`、shots 無 framing／lighting／kelvin／lens／move）；A＝正式 registry（content.ls5-core enabled）；B＝同一複本但 content.ls5-core disabled（ASR 在兩邊皆 disabled，避免真 ASR 對 fake 正弦波誤判；其餘 required plugin 由 repo 既有 fake adapter 供應）。兩次皆是正式 `run_pipeline`／plugin host／stage machine／FFmpeg。
- 結果（`ab-summary.json`）：A/B 都 `ok=true`、job `COMPLETED`、master sha256 同為 `63cc6523…`（fake adapter 不消費 style 數值，如實不宣稱像素差異）。

| 項目 | A：content.ls5-core enabled | B：同一 registry、包 disabled |
|---|---|---|
| `receipt.content_source.source` | `plugin`（content.ls5-core 1.0.0） | `none`（skipped：`plugin is disabled`） |
| `director_plan.style.id` | `alu001-alley-crossing` | `new-work-warm-real`（內建預設） |
| style 範圍 | lens `[35,50,85]`、moves `locked/slow-push/crossing-whip`、kelvin `3200–5200`、cut `1500–5000` ms | lens `[35,50]`、moves `locked/slow-push`、kelvin `3800–4800`、cut `2300–8000` ms |
| KEYFRAMES creative digest | `4328f859fe0a7335b61b52a70d723e0182eda6b3ebae1a5638a6a59d7b4d33c0` | `f67d25531d2aa1f023a9c3110d956144ffc7f735163efbe78819732795fec37e` |
| CLIPS creative digest | `99d30fc84a8ca0a4cafaea7bce9e7e03052c13827e42740cf54e518a00e69e82` | `767e4c399d7d79bc77e7f1bd95197e5d5384c4ba3f0512cd1784c4bc161e574e` |
| KEYFRAMES token 差異（A vs B） | framing＝包內「主鏡以 9:16 直式低機位…」；lighting＝「當下場景維持固定窗位…」；palette＝「暖木色、騎樓水泥灰…」 | `35mm 中景`／`暖光`／`低飽和木色、暖灰、自然膚色` |
| CLIPS token 差異（A vs B） | sound＝「本預演與視覺資產採非音訊輸出…」 | `保留室內環境底聲` |
| receipt `ok`／job／master sha256 | true／COMPLETED／`63cc6523…` | true／COMPLETED／`63cc6523…` |
| `creative_ab`（KEYFRAMES／CLIPS） | effective=true／ineffective | effective=true／ineffective |
| staged evidence | `<run>/inputs/content_source.json` 與 receipt `content_source` 相同（plugin／version／asset／sha256／digest） | 無檔；receipt 記 source none 與 skipped 原因 |


- 收據：A `content_source.source=plugin`、plugin／version／asset／sha256／digest 如上，且 `<run>/inputs/content_source.json == receipt.content_source`；B `content_source.source=none`，skipped 記 `content.ls5-core 1.0.0: plugin is disabled`。
- `creative_ab`：兩邊 KEYFRAMES 都 `effective=true`（同 timeline、有／無 director card 的既有受控 A/B）；CLIPS 為 `ineffective`（fake CLIPS adapter 不消費 creative，如實記錄）。這證明創意通道有效、資料包只改變通道內容；不是「資料包已被證明改善畫質」的宣稱。

## 5. 殘留（後續切片／整合者）

1. **內容語意不判定**：style 值是否適合某支片、是否提升品質，不在本切片；本切片只證明接線與可追溯。A/B 的 master bytes 相同是因為假 adapter 不消費 style；真實 adapter 對 style 的消費（npr 1.2.0 內建場景、blender 0.4.0 的 camera／performance token）仍待真引擎 A/B。
2. **shipped 包未宣告 `data` 區塊**：`content.ls5-core` 1.0.0 manifest 沒有 assets／sha256 釘選，loader 因此以 shipped 佈局（settings.style→`style/<id>.json`）解析並計算／記錄 sha256（已與包內 README 記載比對一致）。宣告式 digest 的 fail-closed 由 fixture 包證明；正式包若要「釘選 digest」需在未來版本 manifest 加 `data` 區塊（屬正式資料變更，本切片未做）。
3. **shipped 佈局是相容 fallback**：`style/<selector>.json` 慣例只為既有 1.0.0 包保留；新資料包應使用 manifest `data.assets` 宣告。此慣例已寫入 PLUGIN_SDK §8。
4. **capability catalog 文案未更新**：`production/capability_catalog.py:775` 仍寫「純資料；未接入消費端前不影響成片（後續 L0/L1 切片）」，現已過時；該檔在本切片期間有另一工作者的未提交 P5 變更，為避免混入他人變更，本切片未動它，請整合者更新文案或由 P5 一併處理。
5. **P3 效益帳本未納入資料包**：`plugin_effects` 只涵蓋 stage 插件；內容包目前以 receipt `content_source` 記錄 loaded／provenance。若要在 `/api/plugins` 顯示資料包「已載入」狀態，需 P3/P5 的 additive 欄位（未在本切片擴充）。
6. **來源一致性**：`story` 命令在 run dir 尚未 bootstrap 時以正式 plugin source 解析（唯讀），`run --plugins-from` 稍後才把指定 registry 複製進 run dir；plan provenance 已釘住 asset sha256／manifest sha256，可稽核漂移，但沒有硬性比對兩者。必要時可在 bootstrap 後比對 marker。
7. **web/plugins.js 未加「純資料／免程式碼」標記**：屬 P4 文件列的 P5 使用者面，本次未做（P5 進行中）。

## 6. 提交範圍（explicit）

本切片檔案：

- `production/plugin_registry.py`（僅本切片 hunks；同檔的 P5 `compatibility_view`／`list_plugins` 未提交）
- `tools/new_work_production.py`、`tools/daily_production.py`
- `tests/test_content_pack_consumer.py`（新）、`tests/test_creative_provider.py`（stub 相容）
- `development/PLUGIN_SDK.md`、`RESULT-content-pack-consumer.md`

P5 的 `a9aea59`／`0d06756` 先落地；本切片 commit 在 `0d06756` 之上。因為 `production/plugin_registry.py` 同時有兩人的改動，提交時以當前 diff 重新產生 filtered patch，只 stage 本切片的 5 個 hunks，其餘 6 檔以 pathspec commit；驗證過 commit 不含 `compatibility_view`／P5 `list_plugins` 變更，且 P5 已提交內容完整保留。

## 7. 重現指令

```powershell
cd <integrated-worktree>
$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'
# 本切片測試
python -m pytest tests/test_content_pack_consumer.py -q --basetemp .pytest-tmp\p4
# 真實 A/B（唯讀正式資料，輸出在 .local）
python <local-workspace>\content-pack-consumer\run_evidence.py
```
