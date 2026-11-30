# RESULT — 排程正式驗證音訊契約＋辨識證據（LS5/拍板 S2）

日期：2026-11-30（Asia/Taipei）
基準 worktree：`<integrated-worktree>`（分支
`<internal-branch>`）。工作前 HEAD `d794e72`（S1 gate 程式 + S1 RESULT
docs）、clean。本片程式／測試 commit `1804f47`。
性質：pipeline／測試／文件；不建置 release、不發布、不改 app UI、不寫正式資料
`<data-dir>`、不改已驗收母帶；無付費呼叫，音訊、ASR transcript 與證據只留本機。
Studio 全程關閉（CLI 只走本機 plugin host 與 ffmpeg，不連 Studio／ComfyUI／LLM／網路）。

## 結論

1. **排程正式鏈的交付 verdict 現在也驗音訊契約**，且不破壞舊 verdict：
   - SOUND 在複製/雜湊核對 approved 音訊後，用 `production.output_sanity`
     的 `evaluate_pre_approved_audio` 驗「48 kHz mono PCM16 已核准錄音契約」：
     WAV 標頭取樣率、標頭時長 vs 已核准對白窗、標頭樣本數 vs 已核准
     `audio-receipt.samples`。硬不符 → 於 SOUND fail closed
     （`failure=audio_contract`），不再沿用錯標錄音、也不會開始 render。
   - QC 解出 delivered master 的 audio PCM，驗它是否保留 approved soundtrack 的
     rate／mono／時長／樣本數契約（`failure=qc_output_contract`，deterministic
     不符不重試），並對 delivered 對白窗跑本機 ASR 辨識。
   - 因來源是已核准 P0 Microsoft TTS 音訊，**辨識一律 advisory-only**：低分只記
     evidence，永不因此拒絕已核准音訊。generate（new-work）路徑仍維持 S1 的硬
     recognition gate，兩條路徑共用同一模組。
2. **`ls5-delivery-verdict/1` 的 schema、五個既有 check id
   （probe／duration／audio／full_decode／color）與順序完全不變**；新增 additive：
   - `checks[]` 追加第六項 `voice_output`（PASS 才寫成功 receipt）；
   - 頂層 `voice_output`（pre-approved 契約＋辨識摘要）與 `recognition`；
   - receipt 的 `stages.SOUND.audio_contract`、`stages.QC.voice_output`、
     `stages.QC.recognition`；run dir 的
     `evidence/audio-contract.json`、`evidence/delivery-audio.json`（完整 evidence）。
   - `receipt_problems` 對新版 receipt 要求 additive evidence、保留 legacy check
     ids、拒絕 `voice_output` FAIL 或 hard failure。SCRIPT_VERSION 升到
     `ls5-scheduled-production/4`，舊 run dir 不會被靜默 SKIP。
3. **真實驗收（本機、Studio 關閉）**：
   - 排程正式鏈（approved P0 bundle、正式 installed plugins 唯讀複本）：
     run `eaa38dc0aa6b8fc7` **PASS**；六 checks 全 PASS（5 legacy＋voice_output）、
     master `9de17535…`（613,641 B）、辨識 advisory passed mean 0.773／max 0.833。
     同一 out-root 重跑走 SKIP（新版 receipt 驗證通過、母帶未改）。
   - fresh new-work take（voice 1.1.1）：job `nw-20261130-032111-172a93`
     **COMPLETED**、由 S1 gate 判 PASS（48 kHz、0 hard、辨識 passed
     mean 0.746／max 1.0）、delivery verdict 9/9 PASS。
4. 舊 16 kHz 錯標缺陷的等價 fixture（48 kHz payload 標成 16 kHz header）在
   SOUND 即 **FAIL**（`AUDIO_RATE_MISMATCH`），並寫出證據；QC 層的
   master audio 時長/樣本數不符亦 **FAIL** 且不重試。全部 hermetic、無需 GPU。

## 1. 防的缺陷與契約

S1 已在 generated voice 進 timeline 前擋下「48 kHz 波形寫進 16 kHz 標頭」。
S2 補的是**排程正式鏈**：它不生成語音，只沿用已核准 P0 Microsoft TTS（Zhiwei／
Yating 48 kHz 錄音）與 approved soundtrack，再重新 render 畫面、mux、燒字幕。
舊 QC 只驗 probe／duration／audio（會 decode 到 EOF）／color，因此：

- 若 approved 來源的 WAV 被錯標成 16 kHz（波形未重取樣），mux 會把 3 倍慢的音訊
  照樣封進 48 kHz AAC；舊 `audio` check（stream 存在）與 `duration`
  （max(timeline, soundtrack)）都不會發現。
- 若 delivered master 的音訊時長／樣本數與 approved soundtrack 不一致，舊 QC 也不會
  比對。
- 已安裝的本機 ASR 能力完全沒有被交付 verdict 使用。

S2 把三個既有訊號變成排程鏈契約（`development/CORE-AUTONOMY-RECONCILIATION.md`
§6／§7 S2）：

1. **approved 錄音→WAV 標頭**：48 kHz、mono PCM16、樣本數 = audio receipt，
   header 時長 = 已核准 cue 長度。
2. **delivered master audio→approved soundtrack**：解出的 PCM 必須是 48 kHz mono，
   時長／樣本數與 soundtrack 一致（真實 approved 鏈：12.000 s／576,000 samples，
   delta 0）。
3. **delivered 對白窗→approved 字幕**：本機 ASR 逐句比對 SRT 第一行（主要語言），
   只作 advisory evidence；pre-approved 音訊不得因辨識被拒。

## 2. 實作（重用既有模組；無新平台）

- **`production/output_sanity.py`**（S1 模組，additive +約 350 行）：
  - `evaluate_pre_approved_audio(...)`：pre-approved 音訊契約。
    takes={index, shot, wav, expected_ms, declared_samples, text}、
    soundtrack={wav}、master_audio={sample_rate, channels, frames, duration_ms,
    source}、delivered=（可選，delivered 對白窗辨識列）。回傳結構與 S1 相同
    （`schema=ls5-output-sanity/1`、findings/hard_failures/advisories），另有
    `mode="pre_approved"`、`contract_rate`、thresholds、takes/soundtrack/
    master_audio/recognition。
  - 硬檢查（只這些能 fail closed）：WAV 不可讀／非 mono PCM16、
    header rate ≠ 48000、header frames ≠ 已核准 samples、
    |header 時長 − 已核准 cue| > 120 ms、delivered master audio rate ≠ 48000／
    非 mono、master audio 時長與 soundtrack 差 > 250 ms、樣本數差 > 2048。
  - 辨識：沿用 S1 `_evaluate_recognition`（逐句 similarity＋mean/max），
    但 `mode="advisory"/gate="advisory"`；failed/weak/partial/skipped 一律只記
    advisory finding（`AUDIO_RECOGNITION_ADVISORY`／`_WEAK`／`_PARTIAL`／
    `_SKIPPED`），永不進 hard_failures。
  - `pre_approved_summary(...)`：receipt/verdict 用精簡 additive block
    （不含對白原文與 transcript）。
  - 既有 `evaluate_voice_prep`／`evaluate_master_duration`／`failure_reason`／
    `failure_message` 未改語意；generate 路徑（S1）不受影響。
- **`tools/scheduled_production.py`**：
  - SCRIPT_VERSION → 4；常數 `AUDIO_CONTRACT_RATE=48000`、
    `VOICE_OUTPUT_CHECK="voice_output"`；lazy import `_output_sanity()`。
  - SCRIPT 把每個 approved cue 的主要字幕行存到 `ctx.audio_cues`（供 SOUND 契約
    與 QC 辨識；不加進 receipt，避免複製對白原文）。
  - SOUND（hash 核對與 voice take 檢查之後、render 之前）：跑
    `evaluate_pre_approved_audio`（不跑 ASR，辨識 reason 記
    "deferred to QC"），寫 `evidence/audio-contract.json`；
    `not ok` → `ScheduledError("audio_contract", failure_message(...), "SOUND")`。
  - QC：`_decode_master_audio`（ffmpeg 解 master audio 成 PCM WAV）、
    `_cut_dialogue_windows`（按 approved cue 切 delivered 對白窗）、
    `resolve_transcriber`（已安裝 `asr.faster_whisper`，`LS5_VOICE_ASR_GATE=0`
    只供隔離重現），再跑同一 `evaluate_pre_approved_audio`（含 master_audio 與
    delivered 辨識），寫 `evidence/delivery-audio.json`。
    硬不符 → `ScheduledError("qc_output_contract", ...)`；此 failure 進
    `OUTPUT_CONTRACT_FAILURES`，不跑 QC 重試（同 bytes 重試不可能變好）。
  - 成功 verdict：五個 legacy checks 不變，追加 `voice_output` PASS 與頂層
    `voice_output`／`recognition`；QC stage 與 receipt 同步記錄。
  - `receipt_problems`：要求 `stages.QC.voice_output.ok is True`、
    `stages.QC.recognition.mode == "advisory"`、verdict 有 additive blocks、
    checks 保留 legacy ids 並含 `voice_output` 且全 PASS；
    `delivery_verdict.voice_output` 必須等於 `stages.QC.voice_output`。
  - `_prepare_run_dir` 清空 `evidence/`（避免重跑沿用舊證據）。
  - module docstring 補「audio output contract」與 QC 行為說明。
- **未改** `production/review_video_qc.py`：new-work／auto_producer 的 9-check
  `verify_delivery` 與 `ls5-delivery-verdict/1` 完全不動，舊 receipt 重驗不受影響。

## 3. 閾值與理由（實測校準）

| 檢查 | 硬失敗（fail closed） | 實測對照 |
|---|---|---|
| approved take WAV header rate | ≠ 48000 | 成片 2-48k／3-48k：48 kHz；舊缺陷 class 是 16 kHz |
| approved take header samples vs receipt | 不相等 | 126720／130194 皆相等 |
| approved take header 時長 vs approved cue | |Δ| > 120 ms | take2 Δ0 ms、take3 Δ8 ms（7.625 ms）；錯標 16 kHz 會變 3 倍 |
| approved soundtrack header rate | ≠ 48000 | 48 kHz／12,000 ms |
| delivered master audio header | rate≠48000、非 mono、不可讀 | 解出 48 kHz mono／576,000 frames／12,000 ms |
| master audio 時長 vs soundtrack | |Δ| > 250 ms | 真實 approved 鏈 Δ0 ms；錯標/截斷會是秒級 |
| master audio frames vs soundtrack | |Δ| > 2048 | Δ0；AAC decode 邊界容差沿用 review_video_qc 的 2048 |
| 辨識（pre-approved） | **永不硬失敗** | approved P0 母帶：0.833／0.714（mean 0.773）；S1 已驗證含音樂母帶 line3 0.167 仍應 pass |

辨識只在 pre-approved 路徑全面 advisory；S1 generate 路徑仍是
「mean<0.2 且 max<0.35 才 hard」。因此同一模組不會把已核准的 P0 Microsoft TTS
誤判成缺陷。

## 4. 測試

hermetic、注入 ASR、無 GPU；驗證 additive 契約與 fail-closed 路徑。

- `tests/test_output_sanity_gate.py`（新增 7，共 32 passed）：
  - `test_pre_approved_audio_accepts_valid_48k_bundle`（合法 48 kHz：pass，
    recognition advisory passed）
  - `test_pre_approved_audio_mislabelled_16k_take_fails_closed`（payload 48 kHz、
    header 16 kHz → hard `AUDIO_RATE_MISMATCH`、`failure_reason=AUDIO_RATE_CONTRACT`）
  - `test_pre_approved_audio_master_duration_mismatch_fails_closed`
    （master 3 s vs soundtrack 1 s → `AUDIO_DURATION_SUSPECT`＋
    `AUDIO_SAMPLE_COUNT_MISMATCH`）
  - `test_pre_approved_audio_master_rate_mismatch_fails_closed`
  - `test_pre_approved_audio_recognition_is_advisory_only`
    （ASR 全亂碼 → recognition failed，但 ok=True、只有 advisory）
  - `test_pre_approved_audio_missing_asr_is_skipped_advisory`
  - `test_pre_approved_summary_is_additive_and_keeps_the_contract`
    （summary 保留契約、不含對白原文／transcript）
- `tests/test_scheduled_production.py`（新增 2，共 14 passed）：
  - `test_mislabelled_16k_voice_take_fails_closed_before_rendering`：
    approved source 的 2-48k.wav 標成 16 kHz（同步更新 receipt hash）→ run exit 1、
    stage=SOUND、failure=`audio_contract`、error 含 `AUDIO_RATE_MISMATCH`／
    `16000`／evidence 路徑；無 clips、無 master；evidence JSON 有 hard finding。
  - `test_qc_output_contract_fails_closed_on_master_audio_mismatch`：
    delivered master audio 時長/樣本數不符 → stage=QC、
    failure=`qc_output_contract`、無 master、log 無「QC attempt 2」（不重試）、
    `evidence/delivery-audio.json` 有 hard findings。
  - e2e fixture 改為「approved take 時長 = cue 窗」（50 ms／70 ms、samples
    2400／3360）並斷言 SOUND `audio_contract`、QC `voice_output`、
    `recognition`、verdict 五個 legacy ids 原順序＋追加 `voice_output`、
    qc/verdict additive 相等、`receipt_problems == []`。
  - receipt 驗證新增負向案例：缺 `stages.QC.voice_output`、voice_output ok=False、
    recognition mode ≠ advisory、移除 `voice_output` check、移除 legacy
    check id → 各自有明確 problem。
- **在只含本 commit 的隔離 worktree**
  （`<local-workspace>\scheduled-voice-verdict\verify-tree`，detached `1804f47`）重跑：
  `tests/test_output_sanity_gate.py tests/test_scheduled_production.py
  tests/test_new_work_production.py tests/test_voice_rate_fix.py
  tests/test_voice_determinism.py tests/test_dialogue_window.py` →
  **111 passed in 51.39s**；本片兩個檔案單跑 **46 passed in 12.30s**；
  `ruff check` 本片 4 個 changed files 全過。
- 共享 worktree 期間 capability-discovery 隨後以 `2e897ff` 提交（plugin_registry／
  plugin_dispatch／auto_producer／capability_catalog／new_work 等）。本片 commit
  只含自己的 4 個路徑，未納入他人變更；在其上整合重跑排程鏈仍 PASS（§5.4）。
  該 commit 目前仍有 3 項 `test_voice_determinism` mock 未同步到新的
  `plugin_dispatch.dispatch(..., candidates=)` 介面（非本片檔案），需由該片作者修正；
  隔離 worktree（`1804f47`）無此問題。

## 5. 真實驗收（本機；正式資料唯讀）

環境：正式 installed plugins 唯讀複本
`<local-workspace>\scheduled-voice-verdict\data\plugins`（來源
`<data-dir>/plugins\state.json` sha256 `9238c9da…`；跑前複本 state 亦為
`9238c9da…`，跑後因 plugin outcome 記錄而變，屬預期）。執行目錄為隔離
`verify-tree`（`1804f47`），ffmpeg/ffprobe 走本機 pinned runtime。

### 5.1 排程正式鏈（approved P0 source bundle，Studio 關閉）

命令：

    python -X utf8 -B tools\scheduled_production.py ^
        --data-dir <local-workspace>\scheduled-voice-verdict\data ^
        --source-dir <local-workspace>\<series-workdir> ^
        --out-root <local-workspace>\scheduled-voice-verdict\scheduled-run

| 項目 | 值 |
|---|---|
| run dir | `…\scheduled-run\run-eaa38dc0aa6b8fc7` |
| exit／status | 0／`ok`；SCRIPT_VERSION `ls5-scheduled-production/4` |
| source manifest sha256 | `53bb66b5c969f5d560937a50b26c2a8d62c65b8c7f3da152d32bcab7790dac8c` |
| master | `9de17535b1b9429afa771c7d838918124cde809145f002504f2eddb17db02ba5`（613,641 B、288 frames、12.000 s、BT.709） |
| delivery verdict | `ls5-delivery-verdict/1`、ok=true；checks：probe／duration／audio／full_decode／color／**voice_output** 全 PASS |
| voice_output | ok=true、hard=[]、status=pass；2 approved takes 48 kHz（2640/2720 ms vs cue 2640/2720，Δ0/8 ms；samples 126720/130194 = header）；soundtrack 48 kHz/12,000 ms；master audio decoded 48 kHz/mono/576,000 frames/12,000 ms（Δ0） |
| recognition | advisory、available=true、passed、mean 0.773／max 0.833；逐句 0.833/0.714；`applies_to=delivered_master_dialogue` |
| SOUND audio_contract | pass；advisories=['AUDIO_MASTER_AUDIO_UNVERIFIED','AUDIO_RECOGNITION_SKIPPED']（SOUND 不跑 ASR，QC 才跑） |
| flags | studio_used/comfy_used/llama_used = false |
| re-run | 同一 out-root 重跑 → `SKIP run_id=eaa38dc0aa6b8fc7`、master mtime/hash 不變（新版 receipt 驗證通過） |
| 正式資料 | `<data-dir>/plugins\state.json` sha256 跑前跑後皆 `9238c9da…`（未寫入） |

master 與 S2 前的同 source 真跑（`9de17535…`）逐位元相同：新增驗證不改變交付
bytes，只加 evidence。

### 5.2 fresh new-work take（voice 1.1.1，S1 gate）

命令：

    python -X utf8 -B tools\new_work_production.py run ^
        --run-dir <local-workspace>\scheduled-voice-verdict\new-work-take ^
        --story <acceptance-workdir>\quality-freeze-20261130-0424\inputs\story_spec.json ^
        --plugins-from <data-dir>/plugins

| 項目 | 值 |
|---|---|
| job | `nw-20261130-032111-172a93`、COMPLETED、stage=DONE |
| master | `db219fc394a14e06b04acf9babaf6c920c3afe7424a9f34875c22e980b195008`（2,040,201 B、10.583 s） |
| voice_sanity | ok=true、status=pass、hard=[]；advisory 只有 manifest output contract absent（S1 已知） |
| TTS | 4/4 48 kHz；raw/speech 1760/1741、3360/3242、2720/2644、1440/1310 ms；speech/expected 0.806/1.287/1.130/0.910 |
| recognition | passed；逐句 0.667/0.917/1.0/0.4；mean 0.746／max 1.0 |
| delivery | `ls5-delivery-verdict/1` ok=true、9/9 PASS；`ls5-delivery-receipt/2` ok；shot plan basis=planned（138＋116 frames） |
| 正式資料 | `<data-dir>/plugins\state.json` 跑前跑後皆 `9238c9da…`（`--plugins-from` 只用來源唯讀複本） |

### 5.3 整合重跑（capability-discovery `2e897ff` 落地後）

在共享 worktree HEAD（`2e897ff` + 本片 docs）以同一 approved source、fresh plugin
複本（`…\data-head\plugins`，來源 state `9238c9da…`）與 fresh out-root
`…\scheduled-run-head` 重跑同一命令：**PASS**、exit 0、run `eaa38dc0aa6b8fc7`、
master 仍為 `9de17535…`（613,641 B）、`audio_contract=pass`、
`recognition=passed`；正式 `<data-dir>/plugins\state.json` 跑前跑後皆
`9238c9da…`。整合 HEAD 上本片 46 項測試全過；6 檔合跑 111 passed／3 failed（僅
上述 capability-discovery 未同步的 `test_voice_determinism` mock）。

### 5.4 本機證據

- 排程：`<local-workspace>\scheduled-voice-verdict\scheduled-run\run-eaa38dc0aa6b8fc7\`
  - `receipt.json` sha256 `d82f7d911cf4090e4c46a9c6caeea08f074200c246682dbef5678a66619a99ea`（34,662 B）
  - `evidence/audio-contract.json` sha256 `8806acb857e682d001fd115f68a922dd6f0d37063b701a6b800c1e1cd68022dc`（3,453 B）
  - `evidence/delivery-audio.json` sha256 `15c502070b63b229f55dc958b00276121c2b730fce67e44498e848e53f332c56`（3,010 B）
  - `master/shots-01-03.mp4` sha256 `9de17535…`（613,641 B）、`logs.txt` sha256 `0bbc2d28f09af9f7d1f3bcea39099f924c388c74f5378f3683e4e1aa693341fa`
- new-work：`<local-workspace>\scheduled-voice-verdict\new-work-take\`
  - `receipt.json` sha256 `ae712083d42ab23f14d3487531742c0b2458cd405ba08aafe7cfd1e088f7e21a`（89,590 B）
  - `evidence/voice-sanity.json` sha256 `e35b99ef6c30f12e51113e3ef7c16c08ce226b2b716825d028c158c21bf00aae`（5,866 B）
  - `jobs/nw-20261130-032111-172a93/delivery/delivery-receipt.json` sha256 `217088c250572e6d9d222c4803aceb778c6d30f821858e67b08f2291af688531`（2,308 B）
- 隔離驗證樹：`<local-workspace>\scheduled-voice-verdict\verify-tree`（detached `1804f47`）
- 被驗證來源（未改動）：`<local-workspace>\<series-workdir>\`、
  `<acceptance-workdir>\quality-freeze-20261130-0424\`

重現：

    git -C <integrated-worktree> worktree add --detach ^
        <local-workspace>\scheduled-voice-verdict\verify-tree 1804f47
    # 依 5.1／5.2 命令從 verify-tree 執行（.runtime junction 指回 <runtime-dir>）

## 6. 與 S2 規格（CORE-AUTONOMY-RECONCILIATION §7）的刻意差異

1. **保留排程鏈自己的 5 個 check id，只追加 voice_output；沒有把 QC 換成
   `review_video_qc.verify_delivery` 的 9 checks。** 任務明文要求
   `ls5-delivery-verdict/1` 舊 check ids／verdict shape 不變、additive 為原則；
   排程鏈的 duration 契約是 `max(timeline, soundtrack)`，與 9-check 的
   「duration ≈ frames/fps」語意不同（tiny fixture／合法的 longer soundtrack 會
   被 9-check 誤拒）。new-work／auto_producer 仍以 9-check 為唯一 authority。
2. **S2 spec 建議的 `speech_rate`／recognition 進 verdict 以
   `voice_output`＋`recognition` additive 實作**；pre-approved 音訊不因 ASR
   hard fail，符合本片任務「不誤拒 approved P0 Microsoft TTS」的明確要求。
3. **未把 `evaluate_master_duration` 接成排程硬檢查**：approved P0 鏈的
   master 時長（12.000 s）與計畫（288/24=12.000 s）一致，但排程鏈既有契約允許
   soundtrack 長於畫面 timeline（`expected_duration=max`）；改驗
   「delivered master audio vs approved soundtrack」才是 generated-vs-approved
   契約且不誤拒既有 chain。真實 approved 鏈不存在差異。
4. **未改 installed voice/manifest 或正式 registry**：本片只讀正式 plugins；
   契約參數（48 kHz）記在核心常數與 output_sanity thresholds。

## 7. 殘留與誤判風險

1. **take 時長容忍帶 120 ms** 是寬鬆 sanity band；approved take3 實測 Δ8 ms。
   若未來合法來源的 WAV 尾端 padding 超過 cue 窗 120 ms，會被判 hard；可只改
   `TAKE_DURATION_TOLERANCE_MS` 單一常數或 revert 單檔。
2. **master audio 只驗 rate／mono／時長／樣本數，不比對波形內容**：AAC 有損與
   mux 時間戳讓 bitwise 比對不可行；若來源 soundtrack 被同長度的另一版替換且
   字幕文字未變，只有 ASR 可能給出弱訊號，而且是 advisory。這比舊版（完全沒驗）
   嚴格，但仍不是內容級認證。
3. **ASR unavailable 時 recognition=skipped（advisory）**：符合任務要求，但代價是
   該次 run 沒有辨識證據；deterministic 契約檢查仍照常 fail closed。
4. **pre-approved 模式只支援 mono PCM16 WAV**（沿用 S1 speech-extent 契約）；
   未來若 approved 音訊合法改成 stereo/float，會 hard fail，需先擴充量測。
5. **排程鏈仍不檢查畫面 timeline vs soundtrack 長度**（只驗 master audio vs
   soundtrack）；approved P0 實例兩者相等（12.000 s），但若未來來源出現畫面
   12 s、soundtrack 20 s 的合法／非法組合，本片不會擋。
6. 真實驗收時 npr.illustration 為 1.2.0，re-render 與 approved source 不同
   （`matches_approved_master=False`）；這是排程鏈既有契約（不要求 byte 重現），
   非本片新增風險。approved-master byte 重現仍由
   `LS5_DELIVERY_COLOR=0` 的測試覆蓋。
7. 真實 ASR run-to-run 有變異（S1 已記錄）；pre-approved 路徑只作 advisory，
   不影響 verdict ok。
8. 共享 worktree 期間有 capability-discovery 的未提交變更；本片 commit 只含
   4 個路徑（見 §9），整合者需在其變更落地後重跑相關測試。

## 8. 邊界

- 只改 pipeline／tests／docs：無 release build、無發布、無 app UI 變更。
- `<data-dir>` 只被讀取（plugins 複本）；未改任何已驗收母帶、作廢清單、系列
  狀態或正式 DB。Studio 全程關閉。
- 無付費呼叫；音訊、ASR transcript、plugin 複本與 run dir 只留本機 `.local`。
- 未改 capability selection 相關檔案（plugin_registry／plugin_dispatch／
  capability_catalog／auto_producer／new_work）；本片唯一更動的 shared 檔案是
  `production/output_sanity.py`（S1 模組）與 `tools/scheduled_production.py`。

## 9. Commit

- `1804f47` — scheduled production: enforce approved audio contract and advisory
  recognition（4 files，+939/−26：`production/output_sanity.py`、
  `tools/scheduled_production.py`、`tests/test_scheduled_production.py`、
  `tests/test_output_sanity_gate.py`）。
- 本文件：接續的 docs commit（`git log -- RESULT-scheduled-voice-verdict.md`）；
  未包含其他工作者的未提交變更。
