# 系列延續與重用證據（新作｜series continuity & reuse）

2026-11-30（Asia/Taipei）。隔離 worktree <integrated-worktree>，分支
<internal-branch>，清潔基線 d8f9aa5。Python python（3.14.10）。
全程未寫入正式資料根 <data-dir>、未改 app/UI/payload、未裝插件、未發布、未呼叫任何模型或付費 API；
既有已驗收母帶與收據只讀。

## 0. 結論

| 項目 | 結果 |
|---|---|
| 新工具 | tools/series_state.py（確定性，無 LLM）：每個系列於 caller 指定 state root 記錄已驗收作品 |
| 預生成檢查 | tools/new_work_production.py story/run 於 staging／建 job 前執行 anti-formula＋continuity |
| 反公式化 | 標題重複、對話＋動作 3-gram Jaccard 超過門檻（預設 0.5，可調）、與前一作品同結構簽名（鏡數／對白數／開場／衝突／收束 motif buckets）→ **預設阻擋**；--allow-similar 記錄明示 override |
| 延續性 | 已知角色名／角色定位、未知角色警告（可用 --allow-new-character 或 spec 宣告為刻意新增）、系列主角缺席警告、前一作品道具消失未提及警告、settings anchor 記錄、系列規則（warning/error）；warning 進 receipt/state，error 阻擋 |
| 重用 | run/story --series S --reuse-from W：沿用先前已驗收 style profile（palette/lens/camera/lighting tokens，經既有 production.creative_binding）與 voice settings；逐欄被新故事覆寫；receipt 記 reuse_source／style sha256／story sha256 |
| 狀態寫入 | 只在 caller state root（預設 <series-state-dir>；正式根 <data-dir> 由 STATE_ROOT_FORBIDDEN 拒絕）；check 只讀 |
| 聚焦測試 | **39 passed**（tests/test_series_continuity.py 15＋既有 tests/test_new_work_production.py 24），23.01s；無網路／無生成／無付費 |
| 證據檢查 | 重複作品 exit 2（3 triggers，similarity 1.0）；self-comparison exit 2；不同作品 exit 0（similarity 0.0197，4 個道具 warning）；同結構不同措辭 exit 2（structure trigger，similarity 0.133）；override exit 0；reuse exit 0 且 plan style sha＝先前 style sha |

## 1. 設計（複用既有契約，不是新管理層）

### 1.1 狀態檔

state root 下每個系列一個 state.json（schema ls5-series-state/1），內容：

- settings.similarity_threshold（預設 0.5）、rules（系列規則）。
- works[]：每件已驗收作品一筆 ls5-series-work/1：
  work_id、run_dir、title、story_sha256、date、cast（角色 id→name/role）、lead、
  settings、props（id＋terms）、dialogue（逐句 shot/speaker/text）、actions、
  similarity_text（正規化對白＋動作）、structural_signature（shot_count、dialogue_count、
  opening/conflict/resolution keyword buckets）、style（id/version/sha256/profile）、
  director_card（version/project_id/sha256）、plugin_versions、master_sha256、voice、
  admission（允許該作品的檢查結果：errors/warnings/override/anti-formula/continuity）。
- 寫入為 temp＋os.replace；同 work id 重記為幂等（re_recorded）。
- 只接受 caller state root；resolve_state_root() 對 <data-dir> 及其子路徑 raise
  STATE_ROOT_FORBIDDEN；check／show 不建目錄不寫檔。

### 1.2 反公式化（anti-formula）

- **標題重複**：正規化（NFKC、去標點、小寫）後與任一已記錄作品相同 → trigger title_repeat。
- **n-gram 相似度**：對白＋動作文字正規化後取字元 3-gram 集合，Jaccard 相似度；與任一已記錄作品
  超過門檻（預設 0.5，可用系列 state settings.similarity_threshold 或 CLI
  --similarity-threshold 調整）→ trigger ngram_similarity，回報最近作品與相似度。
- **結構重複**：與「前一件已驗收作品」結構簽名完全相同（鏡數／對白數、開場／衝突／收束
  motif buckets）且簽名至少有一個可分類 bucket → trigger structure_repeat。未分類（全部空
  bucket）不單獨構成公式化證據，仍由 n-gram 規則把關。
- 觸發時 NewWorkError("SERIES_SIMILAR") 於 staging／建 job 前拋出（story 命令不寫 inputs，
  run 命令不建 job）；--allow-similar 時改記 ls5-series-override/1（flag、時間、triggers）
  並放行，override 進 inputs/series_check.json、state admission 與 receipt。

### 1.3 延續性（continuity）

- **cast**：已知角色名／role 由歷來記錄彙整；未知角色 → warning character_unknown（除非
  --allow-new-character 或 spec series.intentional_new_characters）；已知角色 role 改變 →
  warning character_role_changed；前一件作品的主角（對白句數最多者）不在本作出現 →
  warning lead_absent。
- **props**：由 spec props（宣告優先）或確定性道具詞表從故事文字辨識；前一件作品的 prop 在
  本作無 id 亦無任何 term 提及 → warning prop_missing；新 prop 記為 introduced。
- **settings**：記錄 place/time/weather anchor 與 place_changed；地點變更為資訊而非阻擋。
- **系列規則**（state rules）：require_character／require_prop／forbid_keyword，
  severity warning（進 warnings）或 error（阻擋，series_rule_failed）。
- 全部 warning 進 inputs/series_check.json、receipt series、state admission；error 阻擋。

### 1.4 重用（reuse）

- 驗收作品的 state 記下 director card style profile（production.director_bridge.StyleProfile
  的 palette/framing/lens/moves/kelvin/cut/edit/performance/sound）與 sha256，以及 voice
  settings（device/timesteps/plugin/plugin_version）。
- --reuse-from <work id> 在 staging 前把先前 style 逐欄合併進新 spec（新故事的 style 欄位
  覆寫個別欄位；voice 同理），因此新的 inputs/director_plan.json 與
  production.creative_binding 產生的 KEYFRAMES/CLIPS request 帶著先前 style sha 與
  palette/camera/lens/lighting tokens；CLI 顯式 voice 參數優先於 story 覆寫、再優先於重用。
- receipt series.reuse_source、series.reuse_style_sha256、series.reuse_story_sha256、
  series.voice（source=cli/story/reuse/default），series.anti_formula、series.continuity、
  series.record（work id/state path/state sha256）。
- 已驗收（receipt ok＋delivery verdict PASS＋formal completed verification PASS）才記錄；
  記錄失敗不翻掉已驗收成片，錯誤寫入 receipt series.record.error（如實回報）。

### 1.5 檢查接線

- story：驗證 spec → series_preflight（套用 reuse＋檢查）→ 才 stage_story；成功後寫
  inputs/series_check.json；payload 帶 series。
- run：有 --story 時同上；無 --story 時對已 staged story 重跑檢查（reuse 有變更時重新
  staging）；檢查在建立 job 前完成；receipt 寫入後才把已驗收作品記入 state。
- --series 為 opt-in；--reuse-from／--allow-similar 未帶 --series 時 fail closed
  （SERIES_REQUIRED）。

## 2. 測試

    cd <integrated-worktree>
    python -m pytest tests\test_series_continuity.py ^
        tests\test_new_work_production.py -q --basetemp <tmp-dir>\pytest-series-final
    → 39 passed in 23.01s
    python -m ruff check tools\series_state.py tests\test_series_continuity.py
    → All checks passed!

tests/test_series_continuity.py（15）覆蓋要求：近重複被擋、不同故事通過、--allow-similar
override 入 receipt/state、未知／缺席角色與道具延續性 warning、系列規則 error 阻擋／warning 放行、
reuse 使新 director plan 與 creative_binding request 帶先前 style sha（含單欄覆寫）、state 記錄／
reload roundtrip／幂等、STATE_ROOT_FORBIDDEN 與「check 不建目錄、寫入只在 state root」、
new_work_production.py story CLI 的 block/override/reuse/missing-reuse 與 series_state.py CLI。
tests/test_new_work_production.py 新增 1 支端到端（fake plugins＋ffmpeg，無生成、無付費）：reuse
→正式 pipeline→receipt series 欄位→state 記入第二件作品（master sha、plugin versions、
admission、voice）。

## 3. 證據（重複／self vs 不同）

指令皆在 worktree 執行；證據目錄 <local-workspace>\series-continuity-evidence\（summary.json、
每指令 JSON/exit、reuse-run/、state/、pytest-series.txt、ruff.txt、run-evidence.py）。
state root 為證據目錄，非預設、非正式資料根。

    python tools/series_state.py record --series alu-extra-bowl --state-root <ev>\state ^
        --run-dir <local-workspace>\new-work-acceptance\alu-extra-bowl-20261129-233834
    → exit 0：work alu-extra-bowl-20261129-233834；story sha256 bd939f83…；style sha256 b5594c83…；
      master sha256 4f1e12e7…；date 2026-11-29；props bowl/note/phone/pot；
      cast 角色一/外送員；簽名 2 shots / 4 dialogue

| # | 指令（節錄） | exit | 結果 |
|---|---|---|---|
| 02 | check --story …235323\inputs\story_spec.json | **2** | ok=false；triggers title_repeat、ngram_similarity（1.0，門檻 0.5）、structure_repeat；兩份 story spec byte-identical |
| 03 | check --story …233834\inputs\story_spec.json（self） | **2** | 同 02：similarity 1.0，三個 triggers |
| 04 | check --story tests\fixtures\series_continuity\distinct_episode.json | **0** | ok=true；similarity 0.019663；warnings 4×prop_missing（bowl/note/phone/pot；本作 introduced ladle/money）；lead_absent=false；place_changed=true |
| 05 | check --story …\structural_repeat.json | **2** | ok=false；僅 structure_repeat（similarity 0.133117 < 0.5，證明結構規則獨立生效） |
| 06 | check …235323… --allow-similar | **0** | ok=true；override {flag:--allow-similar, triggers:[title_repeat,ngram_similarity,structure_repeat]} |
| 07 | new_work_production.py story --run-dir <ev>\reuse-run --spec distinct_episode.json --reuse-from alu-extra-bowl-20261129-233834 | **0** | reuse_source＝先前 work；先前 style sha b5594c83…＝staged director_plan.json style sha＝creative_binding KEYFRAMES block style_sha256；palette「低飽和木色，暖琥珀燈光，濕冷藍夜」；voice {device:cuda, timesteps:10} source prior_work |
| 08 | new_work_production.py story … --spec 235323 story | **2** | SERIES_SIMILAR；run dir 未建立（未 staging、未建 job、未生成） |
| 09 | show | **0** | works 僅 [alu-extra-bowl-20261129-233834]（被擋作品未入 state）；threshold 0.5 |

正式資料根守衛：SeriesState(<data-dir>\series-state) → STATE_ROOT_FORBIDDEN（未嘗試寫入）。
tests/test_series_continuity.py::test_state_root_never_under_the_formal_data_root 以 monkeypatch
指向臨時 formal root，驗證 root 本身與子路徑皆拒絕、寫入只在 state root、check 不建目錄。
正式資料實測未變：<data-dir>/receipts.sqlite3 86,286,336 bytes、sha256
fe746332fb5d0572d0395e310ecad592df1998cab51b5e585c33789a4c5c736f，與前一任務收據記錄相同。

## 4. 邊界

- 新增／修改：tools/series_state.py（新）、tools/new_work_production.py（story/run 接線）、
  tests/test_series_continuity.py（新）、tests/test_new_work_production.py（+1 端到端）、
  tests/fixtures/series_continuity/*.json（3 個確定性 fixture）。
- 未改：app/UI/payload、release toolchain、插件安裝、已發布 repo、Windows 排程；未重啟或改 port。
- 未寫：<data-dir>（正式資料根）；已驗收母帶／receipt 只讀（series_state.record_run 只讀
  run dir 檔案並計算 sha256；證據 07 的 reuse-run 為本次新目錄）。
- 未呼叫：LLM／provider／ComfyUI／付費 API；fixtures 與既有驗收 story 為輸入。

## 5. 殘餘

- 相似度門檻（0.5）與 3-gram、motif／prop 詞表以本系列兩件作品＋fixtures 校準；新主題若無
  motif 命中，結構規則不單獨阻擋（交由 n-gram），詞表需按新系列內容擴充。
- 道具辨識為確定性詞表（宣告 props 優先）；未宣告且詞表未收錄的道具不會被追蹤。
- 系列規則僅三種（require_character／require_prop／forbid_keyword）；更複雜規則需另立資料契約。
- 舊收據（本變更前產生）無 timesteps 欄位，記錄時補工具預設 10；新收據完整記錄。
- 記錄 state 失敗不會翻轉已驗收成片，只寫入 receipt series.record.error；若需硬性阻擋，需
  另立政策（未在此變更加入）。
- --generate-provider 的 creative 文字在檢查前產生（既有路徑）；gate 仍在其後、任何
  staging／job／媒體生成之前阻擋，避免重複付費生成需另接 provider 前置 brief 檢查（未做）。
