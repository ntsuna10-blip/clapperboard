# RESULT — 輸出 sanity gate：取樣率／語速／辨識契約（LS5/拍板 S1）

日期：2026-11-30（Asia/Taipei）
基準 worktree：`<integrated-worktree>`（分支
`<internal-branch>`）。工作前 HEAD `d9f6af4`、clean；期間另一個 docs commit
`ced16b4`（plugin ecosystem 對帳）先落地，本片 commit 以其為 parent。
性質：pipeline／測試／文件；不建置 release、不發布、不改 app UI、不改已驗收母帶／正式資料；
無付費呼叫，音訊與證據只留本機。

## 結論

1. **已建立最小確定性 gate**：`production/output_sanity.py` 將三個一直存在、卻從未被交叉
   檢查的訊號變成 fail-closed 契約：文字→預期語音時長、導演計畫→對話窗、plugin 回報的
   WAV rate/sample 數→WAV 標頭（manifest 有 `output` schema 時一併驗證）。再加可選的本機
   ASR 辨識 gate（相似度逐句＋聚合）。
2. **接在正式 new-work 的 AUDIO_PREP、timeline 產生之前**（也在 ASSEMBLE 之前）：硬失敗即
   `AutoStageError`，不寫 timeline、不產生母帶、不跑 QC verdict；通過時
   `evidence/voice-sanity.json`、receipt `job.artifacts.voice_sanity`、
   `voice_tts.lines[].recognition`、`quality.measurements.voice_sanity` 與 anti-slop #101
   證據同步落地。
3. **真實驗收（本機 ASR＋正式 installed plugins）**：
   - (a) 已作廢的 16 kHz 錯標 take `780937ab…`：**FAIL**，hard
     `AUDIO_DURATION_SUSPECT`／`AUDIO_WINDOW_OVER_PLAN`／`AUDIO_RECOGNITION_LOW`；
     逐句語音為預期 2.493–4.788 倍、對話窗為計畫 2.49–2.95 倍、辨識相似度全部 0.0；
     同一 take 的 19.5 s 母帶 vs 計畫 6.44 s（3.028x）亦 FAIL。
   - (a2) 另一支 16 kHz take（`87101059…`，28.5 s vs 10.56 s = 2.699x）：**FAIL**。
   - (b) 已驗收 take1 `b03b6f51…`（48 kHz）：**PASS**；語音 0.806／1.287／1.130／0.910
     倍、對話窗 0.870／0.819 倍、ASR 0.667／0.917／1.0／0.4（mean 0.746、max 1.0）、
     母帶 10.583 s vs 10.560 s（1.002x）。
   - (c) 用**已 commit 的程式**、正式 installed 1.1.1／npr 1.2.0／blender 0.4.0 重新跑一支
     fresh take（job `nw-20261130-025905-8eddef`，158.6 s）：receipt PASS、delivery 9/9、
     gate PASS、辨識 mean 0.746／max 1.0；receipt 記錄的 evidence 與
     `evidence/voice-sanity.json` 逐位元相同（JSON 相等）。
4. 沒有 voice/ASR 能力時**行為與舊版相同**：gate 只接在 new-work 的 voice executor；沒有
   voice 行時回 `skipped`（advisory），未改 `auto_producer._default_audio_prep` 的其他 caller。
   ASR 不可用記 `skipped`（不是 pass、也不是 fail），ASR 個別行失敗記 `partial` advisory。

## 1. 防的缺陷與三個既有訊號

VoxCPM2 1.0.0／1.1.0 把模型 48 kHz 解碼波形寫入 16 kHz WAV 標頭（未重取樣）：播放慢
3 倍、音調低 3 倍、不可辨識，但 delivery verdict 9/9 PASS，11 支母帶作廢。舊 verdict 只驗
「有音軌、樣本數對」，master duration 又與被拉長的 timeline 一致；真正缺的是把已有訊號交叉
比對（`development/CORE-AUTONOMY-RECONCILIATION.md` §6）：

1. 文字→預期時長：`SPEECH_MS_PER_CHAR=180`（沿用既有規劃假設，只當寬鬆 sanity band）。
2. 導演計畫→對話窗：每鏡 speech window vs `director_plan.shots[].duration_ms`。
3. plugin reply→WAV 實際內容：header rate、sample 數、sha256；manifest `output` schema 若
   存在則一併驗證（`plugin_registry.run` 已會驗 reply，但舊 plugin 沒有宣告 `output`）。

## 2. 閾值與理由（全部用實測數字校準）

| 檢查 | 硬失敗（fail closed） | Advisory | 實測對照 |
|---|---|---|---|
| WAV header rate vs plugin reply | 不相等 | reply 無 `sample_rate` | 1.1.1：4/4 都是 48000；舊 1.0.0 回 16000 且標頭也 16000（rate 檢查本身不會抓，靠下面的時長） |
| WAV frames vs reply `samples` | 不相等 | — | 1.1.1 4/4 相等 |
| reply `sha256` vs 檔案 | 不相等 | — | 管線另已檢查；gate 對 evidence 模式再驗一次 |
| manifest `output` 契約（存在時） | required 欄位缺、`sample_rate` enum 不符 | manifest 未宣告 → `AUDIO_MANIFEST_CONTRACT_ABSENT` | 已安裝 voice 1.1.1 目前未宣告（見 §7） |
| 逐句 speech vs `len(text)*180ms` | ratio < 0.5 或 > 1.5 | 0.67–1.35 之外 → `AUDIO_DURATION_DEVIATION`；raw/expected > 2.2 → `AUDIO_RAW_PADDING`（尾端靜音） | 1.1.1：0.806／1.287／1.130／0.910；舊 16 kHz：2.399–4.788 |
| 每鏡 dialogue window speech vs 計畫 | ratio > 1.5（只硬上限） | > 1.25 → `AUDIO_WINDOW_ABOVE_PLAN` | 1.1.1：0.870／0.819；舊：2.44–2.95。**低於計畫不硬失敗**：動作鏡的計畫本來就可能遠長於對白窗 |
| 母帶總長 vs 計畫總和（helper，供 S2 重用） | ratio > 1.5 或 < 0.5 | — | 1.1.1：1.002；作廢 780937ab：3.028；舊 87101059：2.699 |
| 本機 ASR 聚合辨識 | mean < 0.2 **且** max < 0.35 | mean < 0.5 → `AUDIO_RECOGNITION_WEAK`；部分行失敗 → `AUDIO_RECOGNITION_PARTIAL`；不可用 → `AUDIO_RECOGNITION_SKIPPED` | 乾淨 TTS 0.667／0.917／1.0／0.4（mean 0.746）；含音樂母帶逐 cue 0.667／0.917／1.0／0.167（mean 0.688，短句低分仍 pass）；舊 16 kHz 0.0–0.182（多數 run fail，見 §8 變異） |

理由：band 以「同一句話的可信時長範圍」為準，不是創作規則。合法 1.1.1 take 的最低值
0.806 距離硬下限 0.5 有約 1.6 倍裕度；舊缺陷是 2.4 倍起跳，兩者完全不重疊。對話窗只擋
「異常變長」（膨脹的 timeline），不擋合法的「遠短於動作計畫」。

## 3. 實作（重複使用既有模組；無新平台）

- **`production/output_sanity.py`**（新，753 行含註解）：
  - `read_wav_header`、`measure_speech_extent`（由 `tools/new_work_production.py` 搬入，
    讓 timeline 與 gate 量同一批樣本）、`evaluate_voice_prep`、
    `_evaluate_recognition`、`resolve_transcriber`（走既有
    `plugin_dispatch`→`plugin_registry.select_plugin/run`→installed
    `asr.faster_whisper`，不新增 dispatch）、`asr_gate_enabled`（`LS5_VOICE_ASR_GATE=0`
    只供隔離重現，receipt 記 skipped）、`evaluate_master_duration`（S2 可重用）、
    `failure_reason`／`failure_message`／`summary`。
  - finding 結構（可放 receipt/quality）：
    `{code, severity: hard|advisory, message, file, field, expected, actual, line_index, shot}`。
  - 模組只依賴 stdlib＋`production.text_similarity`；ASR/registry 只在實際需要時 import。
- **`production/text_similarity.py`**（新，47 行）：把原本
  `production/last_day_audio_scan.normalize` 的 zh-TW 簡繁／標點／妳你正規化抽成無
  faster-whisper 依賴的共用函式；`last_day_audio_scan` 重新匯出（呼叫端不變）、
  `locked_dialogue_review.transcribe` 改用共用實作。`SequenceMatcher` 比對沿用既有做法。
- **`tools/new_work_production.py`**：`voice_audio_prep_executor` 在 dialogue window
  寫出後、`_default_audio_prep` 之前跑 gate；gate 只讀 `installed_manifest`（讀不到視為
  無契約）、以 `_plan_shot_ms` 讀 director plan；成功時
  `result["voice_sanity"]=sanity` 進 job artifacts→receipt；`voice_tts.lines[]` 增
  `sample_rate`／`sample_rate_source`／`recognition`；`voice_tts.recognition` 記聚合；
  stage evidence 記 gate 摘要；失敗 raise `AutoStageError`（reason 見下）。
- **`production/failure_codes.py`／`production/auto_producer.py`**：新增
  `F-AUDIO-CONTRACT`（layer `audio_contract`，minimal_fix 指向
  `evidence/voice-sanity.json`）；reason 對照：`AUDIO_RATE_CONTRACT`／
  `AUDIO_DURATION_SUSPECT`／`AUDIO_RECOGNITION_LOW`／`AUDIO_WAV_INVALID`／
  `AUDIO_CONTRACT_UNVERIFIED`。這些 reason 進 `_OUTPUT_CONTRACT_NO_RETRY`：同一 seed
  重跑只會得到同樣 bytes，不重試、不重複燒 GPU。
- **沒有 gate 能力時**：沒有 voice 行 → `ok=true, status="skipped"`＋
  `AUDIO_SANITY_NO_VOICE` advisory；ASR 不可用 → `recognition.status="skipped"`＋
  advisory。沒有改 `_default_audio_prep` 的其他 caller（排程／legacy voice 的語速與
  plan 契約不同，硬套會誤拒；可由 S2 直接呼叫同一 helper）。

## 4. 正式整合證據位置

- gate 原始結果：run dir `evidence/voice-sanity.json`（通過與失敗都寫）。
- receipt：`job.artifacts.voice_sanity`（完整 lines/window/manifest/recognition/findings）、
  `job.artifacts.voice_tts.recognition`（聚合）、
  `job.artifacts.voice_tts.lines[].recognition`（逐句 similarity＋transcript）、
  `quality.measurements.voice_sanity`（摘要）、anti-slop #101 evidence。
- 失敗時：job `failure_code=F-AUDIO-CONTRACT`、`failure_message` 含前 3 個 hard finding
  與 evidence 路徑；stage 停在 `AUDIO_PREP`；無 timeline／master／verdict。

## 5. 測試

- 新增 `tests/test_output_sanity_gate.py`（25 passed，hermetic：合成 WAV、注入 ASR）：
  - `test_rate_contract_rejects_header_mismatch`（回報 48000、header 16000 → fail closed）
  - `test_duration_budget_rejects_three_times_slow_line`（12 字 5280 ms＝2.444x → fail；
    1760 ms 的 1.1.1 線 → pass）
  - `test_speech_budget_rejects_dialogue_window_over_plan`（378 vs 138 frames 的
    window/plan 形狀 → `AUDIO_WINDOW_OVER_PLAN`）
  - `test_short_dialogue_window_against_action_heavy_plan_is_not_hard`（防誤拒）
  - `test_manifest_output_contract_requires_declared_fields`／
    `test_manifest_output_contract_enum_is_enforced_on_header`（契約存在時）
  - `test_recognition_gate_rejects_unintelligible_max_similarity`（mean 0／max 0 → fail）
  - `test_recognition_gate_does_not_fail_a_good_master_with_one_short_line`（用
    `b03b6f51` 實測 transcript fixture：0.667／0.917／1.0／0.167、mean 0.688、max 1.0 →
    pass，短句低分記 `low_lines`）
  - `test_recognition_gate_records_similarity`（逐句＋聚合入 summary）
  - `test_asr_unavailable_records_skipped_not_failure`、
    `test_asr_error_records_partial_and_does_not_fail`、
    `test_no_voice_lines_keeps_no_gate_behaviour`
  - `test_valid_1_1_1_take_passes_every_check`（四句＋計畫＋辨識全 pass）
  - `test_master_duration_flags_the_mislabelled_take`（19.5 s/6.44 s＝3.028 → fail；
    10.583 s/10.56 s＝1.002 → pass）
- `tests/test_new_work_production.py`（31 passed）：新增
  `test_full_pipeline_rejects_slow_voice_before_qc`（fake voice 寫 3x 時長 → job FAILED
  at AUDIO_PREP、`F-AUDIO-CONTRACT`、無 timeline/master、evidence 有 hard finding）與
  `test_full_pipeline_recognition_gate_fails_closed_on_unintelligible_asr`（fake ASR 回
  無關文字 → recognition failed、fail closed）；既有 full-pipeline 測試新增 gate
  evidence 斷言；fake voice fixture 改為合理時長（舊 1.4+0.08*len 會超出寬鬆 band）。
- `tests/test_voice_determinism.py`（fixture 改為合理 non-silent 訊號）、
  `tests/test_voice_rate_fix.py`、`tests/test_dialogue_window.py`：24＋全部 pass。
- **在只含本 commit 的隔離 worktree（`<voice-workdir>-sanity-gate\verify-tree`，
  HEAD 97f34ce）重跑**：
  `90 passed in 34.34s`（gate＋new-work＋voice determinism／rate＋dialogue window）；
  `ruff check` 全部 changed files 通過。
- 既存、與本片無關的環境失敗：`tests/test_review_video_qc.py` 4 項因本機
  `LS5_FFMPEG_BIN\ffmpeg.exe` 路徑不存在而 FileNotFoundError；
  `tests/test_comedy_production.py` 收集失敗（`production.comedy_story` 不在本
  worktree）。兩者皆未經本片修改，也未作為驗收證據。

## 6. 真實驗收（本機；正式資料唯讀）

證據：`<voice-workdir>-sanity-gate\acceptance\acceptance.json`
（sha256 `8344b0ef9b18268d91e072bb85513c264b7623bf5adcb8cb6d7c75c93691078b`，
gate code HEAD `df5f5d3`、module sha `6bcce5b7…`）。
ASR：installed `asr.faster-whisper 1.0.0`、faster-whisper-small CPU int8、language=zh
（與 music-bed／final-master 同一設定），透過 plugin dispatch 對**本機唯讀 registry 複本**
執行（`<data-dir>/plugins` state sha `9238c9da…` 未變；複本 state sha 因記錄 outcome
而變，屬預期）。

| 情境 | 對象 | gate 結果 | 逐句 speech/expected | 對話窗/計畫 | ASR 逐句（mean／max） | 母帶/計畫 |
|---|---|---|---|---|---|---|
| (a) 作廢 16 kHz | `music-bed-20261130/music`（voice 1.1.0、master `780937ab…`，sha 核對相符） | **FAIL**：`AUDIO_DURATION_SUSPECT`＋`AUDIO_WINDOW_OVER_PLAN`＋`AUDIO_RECOGNITION_LOW`；reason `AUDIO_DURATION_SUSPECT` | 2.493／4.788／2.961／3.556 | 2.952／2.490 | 0.0／0.0／0.0／0.0（0.0／0.0）status failed | 19.500 s/6.440 s = **3.028x FAIL** |
| (a2) 舊 16 kHz | `voice-determinism/takes-20261130/run1`（master `87101059…`） | **FAIL**：同三類 hard（reason `AUDIO_DURATION_SUSPECT`） | 2.399／3.844／3.373／2.701 | 2.595／2.439 | 0.0／0.0／0.0／0.182（0.064／0.182）status failed | 28.500 s/10.560 s = **2.699x FAIL** |
| (b) 已驗收 48 kHz | `voice-music-final/take1`（master `b03b6f51…`，sha 核對相符） | **PASS**（無 hard；advisory 僅 manifest contract absent） | 0.806／1.287／1.130／0.910 | 0.870／0.819 | 0.667／0.917／1.0／0.4（0.746／1.0）status passed | 10.583 s/10.560 s = 1.002x PASS |
| (c) fresh take（正式管線） | job `nw-20261130-025905-8eddef`、158.585 s、voice 1.1.1、master `8a4e9d3f…`（10.583 s/254、delivery 9/9、receipt sha `2d3b1006…`） | receipt PASS；receipt 內 gate **PASS**（hard 0、advisory manifest absent）；重播 gate 亦 PASS；evidence 與 artifact JSON 相等 | 0.806／1.287／1.130／0.910 | 0.870／0.819 | 0.667／0.917／1.0／0.4（0.746／1.0）status passed | 10.583 s vs 計畫 10.560 s（1.002x） |

fresh take 的逐句辨識與 1.1.1 兩支正式 take 相同（TTS WAV sha 相同）；shot plan 回到
138＋116 frames（basis planned，與已驗收 take 相同）。未寫入 `<data-dir>`、未覆寫任何
已驗收母帶。

## 7. 與 S1 規格（CORE-AUTONOMY-RECONCILIATION §7）的刻意差異

1. **ASR 不可用時記 `skipped`（不是 fail closed）**：本片任務明確要求「ASR plugin
   unavailable → record skipped (not fail)」，且 deterministic 檢查才是必要防線；ASR 只是
   第二層。若未來要改回 fail closed，只需在 `voice_audio_prep_executor` 把
   `recognition.status=="skipped"` 升級為 `AutoStageError`（單一 hunk）。
2. **沒有改 installed voice 1.1.1 manifest 加 `output` schema**：那會需要重裝 plugin／改
   formal registry（不在「pipeline/tests/docs only、不改正式資料」邊界內）。gate 已完整支援
   契約存在時驗證（測試涵蓋 required／enum），目前實跑記
   `AUDIO_MANIFEST_CONTRACT_ABSENT` advisory；follow-up 可連同 reinstall rollback 一起做。
3. **沒有把 band 搬進 `auto_producer._default_audio_prep`**：該函式另有排程／legacy voice
   caller，語速與 plan/對話窗證據不同，硬套有真實誤拒風險。gate 以
   `evaluate_voice_prep`／`evaluate_master_duration` 對外重用，S2 可直接接 verdict。
4. 未改 delivery verdict（S2）與 `review_video_qc` 的 9 個 check id；本片只新增 additive
   receipt/quality evidence，舊 receipt 重驗不受影響。

## 8. 殘留與誤判風險

1. **時長 band 是寬鬆 sanity band**：合法 1.1.1 實測 0.806–1.287，硬界限 0.5/1.5。
   非常快（<0.5）或非常慢（>1.5）但合法的 TTS／聲線會被判 hard；這是刻意的保守取捨
   （誤拒可看 evidence 單 hunk revert／放寬常數），尚未用人耳或更多聲線校準。
2. **ASR 在不可辨識音訊上 run-to-run 會變**：同一支 16 kHz take 兩次量測可從
   mean 0.084／max 0.167（failed）變 mean 0.193／max 0.364（advisory，因 max 略高於
   0.35）。因此 recognition 只作第二層；deterministic 時長／窗檢查在該 take 上恆為
   FAIL（2.4–3.8x），不會漏。反之，若未來出現「語速正常但內容錯」的缺陷，且 ASR 不可用，
   目前不會被擋（記 skipped）——這是本片最明確的殘餘風險。
3. **辨識只轉錄乾淨 TTS 行，不轉錄含音樂母帶**：母帶含音樂的逐 cue 證據仍沿用
   `RESULT-final-master.md`（整軌 0.675、line3 0.182），未進本 gate；S2 若要驗交付母帶
   需另接（且需避免音樂 bed 造成誤拒）。
4. **ASR 個別行錯誤 → partial advisory、不 fail**：避免暫時性 ASR 故障阻斷正式產線；
   代價是該次 take 的辨識覆蓋不完整（receipt 有 errors 記錄）。
5. **WAV layout 硬要求 mono PCM16**：與既有 speech-extent／timeline 契約一致；若未來
   voice plugin 合法輸出 stereo/float，需先擴充量測再放寬，否則會 hard fail（fail closed）。
6. **manifest 契約目前不存在**：只驗 reply rate／samples／sha 與時長；若 plugin 正確回報
   一個錯誤但自我一致的 rate（如舊 1.0.0 的 16000），rate 檢查不會抓，仍靠時長 band。
7. **母帶總長 helper 已可用但尚未接 verdict**：S2 接上後才能對「交付檔案」層級 fail closed；
   本片只用於驗收證據與未來重用。
8. 沒有做人耳試聽；辨識相似度不是逐字正確率（短句／同音字／簡繁差異已用正規化吸收，
   但仍有模型變異）。

## 9. 本機證據位置（不進 repo）

- gate 驗收彙總：`<voice-workdir>-sanity-gate\acceptance\acceptance.json`
  （sha256 `8344b0ef…`；內含四情境完整 findings／recognition／master sha 核對）。
- fresh take：`<voice-workdir>-sanity-gate\take-fresh\`（receipt.json 83,180 B、
  evidence/voice-sanity.json 5,830 B、master `8a4e9d3f…`）與 `take-fresh.log`。
- 參照 code：`<voice-workdir>-sanity-gate\verify-tree`（detached 97f34ce）。
- 正式 plugins 唯讀複本：`<voice-workdir>-sanity-gate\data\plugins\`
  （source state sha `9238c9da…`）。
- 被驗證的原始證據（未改動）：
  `<acceptance-workdir>\music-bed-20261130\music\`、
  `<voice-workdir>-determinism\takes-20261130\run1\`、
  `<voice-workdir>-music-final\take1\`、`INVALIDATED.json`。

重現：

    python -X utf8 <voice-workdir>-sanity-gate\run_acceptance.py
    # fresh take（用已 commit 的程式、正式 installed plugins；只寫本機 run dir）
    python -X utf8 -B tools\new_work_production.py run ^
        --run-dir <voice-workdir>-sanity-gate\take-fresh ^
        --story <acceptance-workdir>\quality-freeze-20261130-0424\inputs\story_spec.json ^
        --plugins-from <data-dir>/plugins

## 10. 邊界

- 只改 pipeline／tests／docs；無 release build／publish、無 app UI 變更、無付費呼叫。
- `<data-dir>` 只被讀取（plugins 複本）；未改任何已驗收母帶、作廢清單或系列狀態。
- 音訊、ASR transcript、plugin 複本與 run dir 只留本機 `.local`。
- 本 commit 只含 S1 hunks：工作樹中 capability-catalog 的未提交變更（capability_catalog／
  plugin_registry／plugin_dispatch 等）未納入；shared file（auto_producer.py、
  new_work_production.py）以 hunk 重建後 commit，`git show --stat` 已核對僅本片 10 檔。

## 11. Commit

- `df5f5d3` — output sanity gate（10 files，+1447/−61；含 `production/output_sanity.py`、
  `production/text_similarity.py`、整合、failure taxonomy、25＋2 個測試）。
- `97f34ce` — tests: drop unused imports in the output-sanity gate tests（1 file，−4）。
- 本文件：接續的 docs commit（`git log -- RESULT-voice-sanity-gate.md`）。
