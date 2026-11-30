# RESULT-content-pack-clamp｜內容包 style cut_ms 套用到鏡長規劃（R1）

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`（分支 `<internal-branch>`）
- 基線：`a6dfd13`（clean；另有其他工作者未提交的 `tests/test_acceptance_smoke.py`、`tools/acceptance_smoke.py`、`?? .pytest-tmp/`，**未觸碰、未納入本 commit**）
- 範圍：修復 `development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md` 殘留 **R1**：「無 style 故事先用預設 `cut_ms [2300,8000]` 規劃，套 shipped content pack（`cut_ms [1500,5000]`）時較長鏡以 DirectorPlan `S01 violates style` 失敗；同一故事明示 style 則通過」。
- 並行註記：本切片工作期間另有工作者把 `ac9c25b`（acceptance smoke）與 `6e5c8f8`（ACCEPTANCE-100 文件）提交到同一分支，兩者與本切片 3 個檔案無交集；本 commit 以其為 parent，只提交本切片 pathspec。行為基線比較仍以 `a6dfd13` 為準。
- 性質：只改既有 creative/content consumer 的規劃點；**沒有改** `production/director_bridge.py` 的 style 驗證、沒有放寬 style 約束、沒有改明示 style 優先權、沒有新依賴／DB／服務／管理層。正式資料 `<data-dir>` 只讀，所有驗證 run dir 都在 `.local`；無 release／publish／accepted master 寫入。

## 1. 結論

1. **R1 已重現並修復**：無 style 長故事（規劃 5730／4830 ms）套 shipped `content.ls5-core` 1.0.0（style `alu001-alley-crossing`、`cut_ms [1500,5000]`）原本以 `S01 violates style` 失敗；現在 `stage_story`／`run_pipeline` 通過，計畫鏡長為 **[5000, 4830] ms**（5730 → 5000 clamp，另一鏡未動），且 clamp 的 requested／applied／原因／範圍來源完整寫入 stage 回傳的 shot plan、`inputs/content_source.json` 與收據 provenance。
2. **根因**：`build_director_plan` 已把資料包 style 換進 `plan.style`，但 `shot_duration_plan` 只讀 `spec["style"]`，無 style 時固定以內建 `[2300,8000]` 規劃，兩者不一致才觸發 DirectorPlan 的 style 檢查（`production/director_bridge.py` 的 `DirectorPlan.references`）。
3. **修法（最小、既有路徑）**：新增 `planning_style(spec, content_style)` 作為唯一 style 解析順序（明示 story style → 已解析 content-pack style → 內建預設），`build_director_plan`、`shot_duration_plan`、`stage_story` 共用；鏡長改在「以有效 style 的 `cut_ms` 為界」規劃，並在 shot plan 每列記錄 `requested_ms`／`bounds_ms`／`bounds_source`／`clamped`／`clamp_reason`。資料包套用時 `content_source` 另加 `shot_duration`（schema `ls5-shot-duration-evidence/1`）列出被 clamp 的鏡與原因；收據 `creative_source.shot_plan` 與 staged marker／收據 `content_source` 一致。
4. **不倒退**：無 style 且無資料包、明示 style 兩條路徑的 DirectorPlan 與 creative digest 與基線 `a6dfd13` **位元相同**；shipped 包短故事（原本即通過）的 plan／creative digest 不變；壞掉的 cut 範圍 fail closed（`CONTENT_PACK_INVALID`／`STORY_INVALID`）。

## 2. 重現（基線 a6dfd13，修復前）

以 shipped 包唯讀解析（`<data-dir>`，plugin `content.ls5-core` 1.0.0、asset `style/alu001-alley-crossing.json`、sha256 `2fc3ae65…`、canonical digest `3d6a51b6…`），載入 acceptance 長故事 `<local-workspace>\plugin-ecosystem-acceptance\s5\integrated-story-nostyle.json`（無 `style`）：

| 項目 | 值 |
|---|---|
| 預設規劃（無 style 無 pack） | shot durations **[5730, 4830] ms**、bounds [2300,8000]（`shot_duration_plan` 只讀 `spec["style"]`） |
| pack `cut_ms` | **[1500, 5000]** |
| `build_director_plan(story, content_style=pack_style)` | **FAIL**：`NewWorkError: director card rejected: 1 validation error for DirectorPlan … Value error, S01 violates style`（`production/director_bridge.py:127-142` 的 `DirectorPlan.references` 要求 `shot.duration_ms` 落在 `style.cut_ms`） |
| 同一故事明示 `rainy-stall-warm`（cut [2300,8000]） | PASS、durations [5730, 4830]、plan style `rainy-stall-warm` |

錯誤原文與 probe 證據：`<local-workspace>\r1-content-pack-clamp\repro.json`、`baseline-real.json`（baseline worktree `a6dfd13` 重跑同一結論）。

## 3. 修正內容（tools/new_work_production.py）

- `planning_style(spec, content_style)`：回傳「規劃／驗證用 style + 來源」：明示 story style（`story_spec`）→ 已解析 pack style（`content_pack`）→ 內建預設（`style_default`）。與原本 `build_director_plan` 的取代順序完全相同，**明示 style 仍永遠優先**。
- `shot_duration_plan(spec, *, content_style=None)`：cut 範圍改由 `planning_style` 取得（預設 [2300,8000] 保持不變）；每列新增 `requested_ms`、`bounds_source`、`clamp_reason`，`clamped` 語意不變。
- `build_director_plan`：style 解析改用 `planning_style`；鏡長改用 `shot_duration_plan(..., content_style=...)`，使 plan 宣告的 style 與實際鏡長一致。
- `content_source_block(..., shot_plan=...)` + `shot_duration_evidence`：pack 套用時在 `ls5-content-source/1` 區塊加 additive `shot_duration`：
  `{"schema": "ls5-shot-duration-evidence/1", "constraint_source": "content_pack", "cut_ms": [[1500,5000]], "clamped": [{"shot": 1, "requested_ms": 5730, "applied_ms": 5000, "reason": "planned 5730 ms is above the style cut_ms maximum 5000"}]}`。
- `stage_story`：`shot_plan` 只算一次（與 plan 同一 style payload），用於回傳與 marker；`content_source.json == staged["content_source"] == receipt.content_source`。
- `creative_source_evidence(..., shot_plan=...)` 與 `run_pipeline`：收據 `creative_source.shot_plan` 使用與 staged plan 相同的有效 bounds；對「先前已 stage 的 run dir」路徑，改以 staged director plan 的 style cut 範圍重建（無資料包／明示 style 行為不變）。
- 未改 `production/director_bridge.py`：style 驗證強度、`style_override_reason`、樣式欄位驗證完全沿用。

## 4. 實測結果

### 4.1 修復後行為矩陣（本工作樹）

| 情境 | style 來源 | plan cut_ms | shot durations ms | 結果 |
|---|---|---|---|---|
| 無 style 長故事＋shipped pack | content.ls5-core | [1500,5000] | **[5000, 4830]**（5730 clamp→5000） | **PASS**（修復前 FAIL `S01 violates style`）；clamp 證據如 §3 |
| 無 style 長故事、無 pack／pack disabled | 內建預設 | [2300,8000] | [5730, 4830] | 與基線 **位元相同**（`director_plan.json` sha256 `8eb869f5…` fixture／`f1896fdd…` acceptance story） |
| 同長故事明示 `rainy-stall-warm` | story_spec | [2300,8000] | [5730, 4830] | **PASS**、位元相同（`78b5f699…`）、無 content marker |
| 無 style 短故事＋shipped pack | content.ls5-core | [1500,5000] | [2870, 2330] | PASS、KEYFRAMES／CLIPS creative digest `4328f859…`／`99d30fc8…` **不變** |
| 無 style 短故事、無 pack | 內建預設 | [2300,8000] | [2870, 2330] | creative digest `f67d2553…`／`767e4c39…` **不變** |
| 顯式 shot `duration_ms` 9000／1200＋pack | content.ls5-core | [1500,5000] | [5000, 1500] | PASS、兩鏡皆記 clamp（pack 範圍不被丟棄） |
| pack `cut_ms` 非法（[5000,1500]、[0,5000]、[1500]） | — | — | — | **FAIL CLOSED**：`CONTENT_PACK_INVALID` |
| story style `cut_ms` 非法（[8000,2300]） | story_spec | — | — | **FAIL CLOSED**：`STORY_INVALID` |

### 4.2 真實 host stage machine（真實 installed pack；run dir 全在 .local）

命令：`python -X utf8 <local-workspace>\r1-content-pack-clamp\real_validation.py`
（`content_from=<data-dir>`、真 plugin host／真 stage machine／真 FFmpeg；媒體 adapter 沿用 repo 既有 fake adapter，與 P4／驗收情境 5 的 e2e 作法一致。證據：`<local-workspace>\r1-content-pack-clamp\real-validation.json`。）

| 項目 | 值 |
|---|---|
| pack run（修復前失敗的故事） | `ok=true`、job `COMPLETED`／`DONE`、elapsed 2.907 s；stages AUDIO_PREP／KEYFRAMES／CLIPS |
| plan | style `alu001-alley-crossing`、cut_ms [1500,5000]、shot durations **[5000, 4830]**、`DirectorPlan.model_validate` PASS；plan sha256 `9e8d2f84…` |
| content_source | source `plugin`、`content.ls5-core` 1.0.0、asset sha256 `2fc3ae65…`、digest `3d6a51b6…`；`shot_duration.clamped` = 5730→5000、原因「above the style cut_ms maximum 5000」；marker == receipt |
| 收據 creative_source.shot_plan | shot1 requested 5730 → 5000、bounds [1500,5000]、bounds_source `content_pack`、clamped true；shot2 4830、bounds_source `content_pack`、clamped false |
| master／delivery | sha256 `8c3de72b…`、268,089 B、288 幀、24 fps、12.0 s；delivery verdict 9/9 PASS；`formal_completed_verification=PASS` |
| 明示 style 對照 | `ok=true`、style `rainy-stall-warm`、durations [5730, 4830]、content_source `story_spec`、無 marker；`director_plan.json` sha256 `78b5f699…` = 基線 **位元相同** |
| 無 pack 對照 | `ok=true`、source `none`、durations [5730, 4830]；plan sha256 `f1896fdd…` = 基線 **位元相同** |
| 正式資料 | `<data-dir>/plugins\state.json` sha256 前後皆 `9238c9da…`、pack style sha256 前後皆 `2fc3ae65…`；**零變更** |

### 4.3 測試

全部用 `python -m pytest ... --basetemp <local-workspace>\r1-content-pack-clamp\…` 在本工作樹執行。

| 集合 | 結果 |
|---|---|
| `tests/test_content_pack_consumer.py`（基線 23 個 test 函式 + 新增 9 個；涵蓋 pack clamp 與證據、明示 style 不被 clamp、無 pack 位元相同、顯式 shot 長度受 pack 邊界、非法 cut 範圍 fail closed、pack 長故事 e2e、pre-staged run dir 收據、真實 installed pack 長故事＋明示 style 對照） | **34 passed** |
| 相關回歸 11 檔（content-pack／new-work／creative-binding／creative-provider／creative-ab／blender-creative-binding／director-bridge／plugin registry／capability identity／daily production／series continuity） | **177 passed** |
| `ruff check tools/new_work_production.py tests/test_content_pack_consumer.py` | All checks passed |

## 5. 邊界遵循

- 只改 `tools/new_work_production.py` 與 `tests/test_content_pack_consumer.py`（＋本文件）；未改 `production/director_bridge.py`、`production/creative_binding.py`、`production/plugin_registry.py`。
- 正式資料只讀：plugin registry 複本／pack style 未寫；所有 run dir、probe、baseline 都在 `<local-workspace>\r1-content-pack-clamp\`（未提交）。
- 沒有 release／publish、沒有 accepted master 寫入、沒有付費 API、沒有新依賴、沒有新 DB／服務／管理層。
- 其他工作者的未提交變更（`tests/test_acceptance_smoke.py`、`tools/acceptance_smoke.py`、`.pytest-tmp/`）未被讀寫或納入 commit。

## 6. 殘留

1. `build_director_plan` 既有的 `cut_high = max(cut_high, 4000)` 地板未動（避免改變明示 style 既有行為）；shipped pack cut 上限 5000 不受影響，若未來資料包宣告 `cut_ms` 上限 < 4000，plan 宣告範圍會比 pack 寬、但鏡長仍以 pack 上限規劃。
2. 「先前已 stage 的 run dir」收據重建以 staged plan 的 style `cut_ms` 為界；正常 pack（上限 ≥ 4000）與 stage 當次結果一致（本輪 e2e 已驗），上述 <4000 邊界時僅收據重建的 bounds 標示可能與原規劃不同。
3. 本輪真實驗證使用既有 fake 媒體 adapter 跑真 stage machine／FFmpeg／installed pack；R1 是規劃期缺陷，未做 ComfyUI／Blender 真引擎重跑（P4／驗收情境 5 的既有真 run 不受本切片影響）。
4. `development/PLUGIN_SDK.md` §8 未同步新增 `shot_duration` additive 欄位說明（避免擴大文件面）；契約以本文件 §3 為準。
5. 修復前後位元基線（`a6dfd13` 專用 worktree）已於驗證後移除；baseline sha256 與探針證據保留在 `<local-workspace>\r1-content-pack-clamp\baseline*.json`。

## 7. 提交範圍（explicit）

本切片 commit 只含以下 3 個 pathspec（其他工作者的未提交變更不納入）：

- `tools/new_work_production.py`：`planning_style`、content-aware `shot_duration_plan`、`shot_duration_evidence`、`stage_story`、`creative_source_evidence`／`run_pipeline` 收據。
- `tests/test_content_pack_consumer.py`：R1 回歸與證據測試（新增 9 個 test 函式／34 passed）。
- `RESULT-content-pack-clamp.md`：本文件。

## 8. 重現指令

```powershell
cd <integrated-worktree>
$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'
# 本切片測試
python -m pytest tests/test_content_pack_consumer.py -q --basetemp ..\..\r1-content-pack-clamp\pytest-tmp
# 真實 stage machine 驗證（唯讀正式資料，輸出在 .local）
python -X utf8 <local-workspace>\r1-content-pack-clamp\real_validation.py
```
