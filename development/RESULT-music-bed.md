# RESULT — 系列音樂床與確定性多軌混音（new-work 產線）

日期：2026-11-30（Asia/Taipei）
基準：worktree `<integrated-worktree>` @ `c99518b`（v2.1.6）；
分支在本輪期間前進了兩個 installer 提交，本變更 commit 疊在 `7662be4` 之上，未觸及 installer 檔案。
性質：本機開發與驗證；音訊資產不發布、不進公開 repo；`<data-dir>` 只讀（plugins 以唯讀副本進 run dir）。

## 結論

1. 以本機 ACE-Step 1.5（MIT，`<models-dir>/ACE-Step-1.5`）成功生成一首原創 instrumental 系列主題：
   37.0 秒、48 kHz、立體聲，asset sha256 `021eee5c866608d5685e7592faa790f331ee22d98d33b736d3f600aa9c01e899`。
   資產與 manifest 存於 `<local-workspace>\series-assets\shop-theme\`，未發布、未提交 repo。
2. new-work 產線新增可選音樂床：`--music-bed <wav> --music-gain-db <n>`，或 `--music-from-series`
   重用系列已驗收作品的音樂床；ASSEMBLE 以單一 FFmpeg `filter_complex`（voice-keyed
   `sidechaincompress` ducking + 既有 `loudnorm=I=-14:TP=-1.5:LRA=11`）混合對白與音樂。
   未給音樂選項時完全不進入新路徑（實測 soundtrack 與解碼音訊 sha256 與改動前一致）。
3. 真實 probe（2 鏡、正式 plugins 與正式 stage machine）：
   - 無音樂 take：交付 verdict PASS，−16.84 LUFS、true peak −1.46 dBTP。
   - 音樂 take：交付 verdict PASS，−16.86 LUFS（差 −0.02 LU）、true peak −1.38 dBTP、無 clipping；
     shot plan 與無音樂 take 完全相同；4 句對白 voice band 能量差 +0.09…+1.87 dB（全部保留）。
   - 音樂存在：對白空檔 40–250 Hz 能量 +31.04 dB；側鏈 ducking 在對白段實測衰減 3.85 dB
     （逐句 5.03／0.60／4.02／5.75 dB），空檔僅 0.64 dB，ducking 深度 3.21 dB。
   - 人聲可辨識度的客觀限制：本機 ASR 對已核准的 Microsoft TTS 參考音可正確轉錄，
     但對 voice.voxcpm2 輸出（本次兩支母帶、既有 quality-freeze take、變速版本）皆無法辨識；
     此為上游語音既有問題，非音樂床造成。音樂床未降低對白（voice bus 與無音樂路徑逐位元相同、
     cue 段 voice band +0.88 dB），詳見 3.1 與第 6 節。
4. 資產已寫入系列狀態（`shop-series`）之已驗收作品，含 asset sha256、授權、模型、混音設定；
   `--music-from-series` 已對真實狀態解析成功（同一 asset sha、gain −16 dB）。
5. 測試：`tests/test_new_work_production.py` 29 passed（含新增 4 支單元 + 1 支端到端音樂床測試）；
   相關套件 97 passed；ruff 乾淨。4 支 `test_review_video_qc.py` 失敗為 worktree 缺少
   `.runtime` 的既有環境問題（`media_runtime.BIN` 指向 worktree 內不存在的 ffmpeg），與本變更無關。

## 1. 生成結果（本機、無雲端）

### 1.1 執行環境修復（必要且已記錄）

安裝的 `<models-dir>/ACE-Step-1.5\.venv` 其 base interpreter（`<python-dir>`）
在搬遷後已不存在（venv trampoline 直接 spawn 失敗）。修復方式：

- `uv python install 3.12` 安裝官方 CPython 3.12.16（無新 Python 套件）。
- 以 uv 重建 `.venv`，把既有 `Lib\site-packages` 原樣移入（不重裝 torch 等套件）。
- 舊 venv 保留為 `.venv-broken-20261130`；`pyvenv.cfg` 備份為 `pyvenv.cfg.bak-musicbed`。
- 模型權重未下載、未改動：`model.safetensors` sha256 `3f6e0797…5ec6cd7db7`
  與 `deployment-receipt.json` 相符，repo revision `19671f4`。

### 1.2 模型與設定

| 項目 | 值 |
|---|---|
| 工具 | ACE-Step 1.5（`ace-step 1.5.0`、tag `v0.1.8`、commit `dce6214…`） |
| 模型 | `ACE-Step/Ace-Step1.5` revision `19671f4…`，checkpoint sha256 `3f6e0797…` |
| 授權 | MIT（模型卡允許商業創作；本資產仍為本機素材，未發布） |
| 模式 | text2music、instrumental、48 kHz；DiT turbo + 5Hz LM 規劃（`thinking=True`） |
| LM | `acestep-5Hz-lm-1.7B`，backend `pt`、`offload_to_cpu=True`（12 GB VRAM 可跑） |
| 設定 | steps 8、shift 3.0、ode、bpm 84、G Major、4/4、seeds `[20261130, 20261131]` |
| Prompt | warm Taiwanese slice-of-life shop drama theme, acoustic folk-pop instrumental, nylon guitar/piano/brushed drums/wood flute, 84 BPM, no vocals |
| 執行 | python 3.12.16、torch 2.7.1+cu128、RTX 5070 11.9 GB、bf16、sdpa；無雲端、無 ComfyUI／llama.cpp／voai |

本機共產生 10 個候選（含 DiT-only 與 LM 規劃、warm／bright caption、不同 steps/shift），
全部 raw sha256 列在 manifest 的 `generation.candidates`。選用 LM warm、seed 20261130
（raw sha256 `6b42c597…`）：其低／中／高頻能量 70.0%／27.7%／2.3%、LRA 4.5 LU，
是同批候選中頻譜最平衡者（DiT-only 批次低頻 83–87%、高頻 <1.5%）。原始 40 秒檔尾端約 4 秒
近無聲，canonical 化裁到 37.0 秒（含 0.3 秒 fade-in、1.6 秒 fade-out），命令與雜湊均記入 manifest。

### 1.3 資產與 manifest

| 項目 | 值 |
|---|---|
| Asset | `<local-workspace>\series-assets\shop-theme\shop-theme-v1.wav` |
| 格式 | pcm_s24le、48 kHz、2ch、37.000 s、10,656,102 bytes |
| sha256 | `021eee5c866608d5685e7592faa790f331ee22d98d33b736d3f600aa9c01e899` |
| Manifest | `<local-workspace>\series-assets\shop-theme\manifest.json`（schema `ls5-series-music-asset/1`） |
| 量測 | integrated −17.43 LUFS、true peak −0.79 dBTP、LRA 4.5 LU、peak −1.0 dBFS、RMS −18.8 dBFS |
| 頻譜 | centroid 347.8 Hz；20–250 Hz 70.0%、250–2500 Hz 27.7%、>2.5 kHz 2.3% |
| 邊界 | `local_only=true`、`published=false`、`repo_committed=false` |

生成 log、候選檔、實驗紀錄與修復腳本都在 `<local-workspace>\series-assets\shop-theme\work\`。

## 2. 實作

### 2.1 檔案與職責

| 檔案 | 變更 |
|---|---|
| `production/series_music.py`（新） | 音樂床資產驗證（sidecar manifest sha256、license、model provenance）、確定性 filter graph 建構、混音 render、receipt evidence |
| `production/auto_producer.py` | 把 ASSEMBLE 拆成 picture／soundtrack／master 三個既有步驟（命令逐字不變）；新增 `assemble_music_bed` |
| `tools/new_work_production.py` | `--music-bed`／`--music-gain-db`／`--music-from-series`；建 job 前驗證、複製 bed 進 workspace、覆寫 ASSEMBLE executor、receipt `music` 區塊、policy、anti-slop #104、series 記錄 |
| `tools/series_state.py` | 已驗收作品記錄 `music`（asset sha/path、license、model、gain、ducking、loudnorm、mix sha），供下一支作品重用 |
| `tests/test_new_work_production.py` | +4 單元（graph、manifest 驗證、series 重用、無音樂命令逐字不變）+1 端到端（fake plugins、同時跑有／無音樂） |

### 2.2 混音 graph（單一 deterministic FFmpeg filter_complex）

```
[0:a]atrim=0:D,aresample=48000,aformat=channel_layouts=mono,highpass=f=100,volume=GAINdB[music]
[N:a]aresample=48000,aformat=channel_layouts=mono,adelay=START|START[dN]   # 每句對白，時序與無音樂路徑相同
[d…]amix=inputs=n:duration=longest:normalize=0,apad=whole_len=TOTAL[voice]
[voice]asplit=2[sc][vox]
[music][sc]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=350:makeup=1:level_sc=1:detection=rms[ducked]
[vox][ducked]amix=inputs=2:duration=first:normalize=0,<既有交付 loudnorm>,
  aresample=48000,aformat=channel_layouts=mono,asetpts,afade=t=out,
  apad=whole_len=TOTAL,atrim=start_sample=0:end_sample=TOTAL,asetpts[aout]
```

- 對白 bus 的音量、延遲、loudnorm 與逐樣本長度（`total_frames × 2000`）與舊路徑相同。
- 音樂 bed 以 `-stream_loop -1` 循環、trim 到 timeline、100 Hz highpass、依 `--music-gain-db` 衰減；
  對白 bus 只當 sidechain key，不重複混入。
- 預設 gain −16 dB；gate 範圍 −60…0 dB；所有參數與 graph sha256 寫入 receipt。
- 早期 probe 抓到 `duration=first` 會把 voice bus 截在第一句長度、漏掉後面對白的缺陷，
  已修為 `duration=longest` 並以真實 take 重新驗證（見第 3 節）。

### 2.3 無音樂行為保持

- 未提供音樂選項時不註冊 ASSEMBLE executor，stage machine 仍呼叫 `_default_assemble`；
  其 picture／soundtrack／master 命令與改動前逐字相同（legacy `inputs/bgm.wav` 分支亦保留）。
- 實測：改動前（`c99518b`）與改動後同一 spec、同 plugins 的無音樂 take，
  `soundtrack-loudnorm.wav` sha256 同為 `6719be49…`、解碼音訊 sha256 相同、
  integrated loudness 同為 −16.84 LUFS、true peak 同為 −1.46 dBTP。
- master MP4 的 sha256 不同，原因在上游 `blender.npr-scene 0.4.0` 重渲染：shot-01 每次 byte 不同
  （546,007 → 546,996 bytes），shot-02 與全部音訊／字幕檔逐位元相同；與音樂功能無關。

### 2.4 Receipt 與系列狀態 provenance

- `receipt.music`（schema `ls5-series-music-mix/1`）：asset source/staged path+sha256、license、model
  （tool/tag/commit/repo/revision/checkpoint sha256）、prompt/settings、gain、ducking 參數、
  loudnorm、premix sha256、graph sha256。
- `receipt.job.artifacts.music_mix` 與 `receipt.stages[ASSEMBLE]` 記錄同一 graph 與 premix。
- 已驗收作品寫入 `<local-workspace>\series-state\shop-series\state.json`
  （sha256 `800a52b4…`），其 `music` 區塊可被 `--music-from-series` 重用；
  重用前會重新核對檔案 sha256，不符即 `MUSIC_REUSE_SHA256_MISMATCH` fail closed。
- anti-slop #104（罐頭配樂）由 `not_applicable` 改為 `measured_support`：記錄 asset 授權／模型／
  混音與 ducking，是否「罐頭」仍保留人類試聽判斷。

## 3. 真實 probe（正式 plugins、正式 stage machine）

run root：`<local-workspace>\new-work-acceptance\music-bed-20261130\`
spec：2 鏡（264 + 204 frames，19.5 s）、4 句對白、場景 slice-of-life。
plugins：voice.voxcpm2 1.1.0、npr.illustration 1.2.0、blender.npr-scene 0.4.0（唯讀複製自 `<data-dir>/plugins`）。

| take | 音訊 | 母帶 sha256 | LUFS | true peak | verdict |
|---|---|---|---|---|---|
| baseline（改動前、無音樂） | aac 48k mono | `18065acd…` | −16.84 | −1.46 dBTP | PASS（9/9 checks） |
| nomusic（改動後、無音樂） | aac 48k mono | `65e50ebc…` | −16.84 | −1.46 dBTP | PASS（9/9） |
| music（`--music-bed`、gain −16） | aac 48k mono | `780937ab…` | −16.86 | −1.38 dBTP | PASS（9/9） |

### 3.1 驗證項目

- **交付 verdict PASS**：三支 `ls5-delivery-verdict/1` 皆 ok、`formal_completed_verification=PASS`；
  music take 另完成 `verify_completed_delivery`。
- **音訊串流合法**：aac、48,000 Hz、mono、916 frames／19.500 s、完整解碼；音訊樣本數 = 936,000
  （19.5 s × 48 kHz），與 timeline 相符。
- **shot plan 不變**：三支 take 的 `shot_frames`（264/204）、`total_frames`、cue 起訖、
  director plan bytes 完全相同；音樂 take 的 ASSEMBLE 只換掉音軌，不影響畫面／時間軸。
- **響度在既有交付目標**：使用同一 `loudnorm=I=-14:TP=-1.5:LRA=11`；實測 −16.86 LUFS（與無音樂
  −16.84 差 −0.02 LU；單趟動態 loudnorm 在此內容的既有結果即約 −16.8），true peak −1.38 dBTP
  （AAC 後比 −1.5 目標高 0.12 dB，仍低於 0、無 clipping，與既有交付同等級）。
- **音樂存在**：對白空檔 40–250 Hz 能量 +31.04 dB、broadband +28.02 dB（相對無音樂 take）。
- **人聲保留**：cue 窗 250–3500 Hz 能量 +0.88 dB（逐句 +0.09／+1.87／+0.82／+0.57 dB），
  4 句全部存在且未被衰減；voice-band SNR（cue vs 空檔）18.57 dB（無音樂 43.67 dB；
  空檔現在有音樂，屬預期），加上 ducking 後語音相對音樂底更高。
- **ducking 實測**：以同一 music bus 單獨 render 兩次（dry 無壓縮 vs ducked 以真實對白側鏈），
  cue 段平均衰減 3.85 dB（逐句 5.03／0.60／4.02／5.75 dB）、空檔 0.64 dB，
  淨 ducking 深度 3.21 dB；graph sha256 `783852b6…`，premix sha256 `beab9d4f…`。
- **人聲 ASR 交叉檢核（限制）**：以已安裝 `asr.faster-whisper 1.0.0`（small、CPU int8）轉錄：
  已核准 bundle 的 Microsoft TTS 參考音（`2-48k.wav`／`3-48k.wav`／`soundtrack.wav`）可正確辨識；
  但 voice.voxcpm2 輸出（本次 nomusic／music 母帶、既有 quality-freeze 的 `line-0000.wav`、
  以及 16k／24k／32k／48k 變速測試）皆為空或幻覺，無法辨識。這是上游 VoxCPM2 語音的既有問題，
  不是音樂床造成；因此「逐字聽懂」無法用本機 ASR 在本輪客觀證明，音樂床對人聲的影響改以
  voice-band 能量、逐句保留與 ducking 量測佐證。證據：`evidence-asr.json`。
- **無 clipping**：true peak < 0 dBTP，完整解碼無錯誤。

### 3.2 音樂段缺陷的發現與修正（誠實記錄）

第一次音樂 take 的 graph 使用 `amix=duration=first`，會把 voice bus 截在
第一句 WAV 長度，導致第 2–4 句對白被 `apad` 補成靜音；該 take 雖通過交付 verdict
（verdict 不檢查逐句對白），但音訊能量分析顯示 cue 段人聲下降。已修正為
`duration=longest`，刪除該 probe 目錄與其系列狀態記錄，重跑並只保留修正後的 take；
舊目錄保留為 audit（`music-bug-missing-voice-20261130-0847`）。

## 4. 測試與 lint

```
python -m pytest tests/test_new_work_production.py -q
# 29 passed in 33.42s
python -m pytest tests/test_auto_producer.py tests/test_auto_producer_control.py ^
  tests/test_auto_producer_safe_control.py tests/test_review_video_qc.py tests/test_series_continuity.py ^
  tests/test_new_work_production.py tests/test_voice_determinism.py -q
# 97 passed, 4 failed（review_video_qc 的 4 支因 worktree 缺 .runtime/ffmpeg，環境既有問題）
python -m ruff check tools/new_work_production.py tools/series_state.py ^
  production/auto_producer.py production/series_music.py tests/test_new_work_production.py
# All checks passed
```

新增測試涵蓋：

1. `test_music_filter_graph_is_deterministic_and_voice_keyed`：filter 字串逐字、ducking、loudnorm、
   gain 範圍、空 voice bus 拒絕。
2. `test_music_asset_manifest_is_verified`：manifest sha256 符合／不符 fail closed、缺檔。
3. `test_series_state_records_and_reuses_the_music_bed`：receipt→series 記錄、`--music-from-series`
   解析、asset 被改動即拒絕、選項互斥與必要參數。
4. `test_no_music_soundtrack_command_is_unchanged`：無音樂 soundtrack 的 FFmpeg 命令**逐字**比對
   （含 legacy `bgm.wav` 分支未動）。
5. `test_full_pipeline_with_music_bed_keeps_shot_plan_and_delivery`：同一 story 跑有／無音樂兩次，
   驗 shot plan/timeline 相同、音樂 take 的 receipt/ASSEMBLE evidence、PASS、loudness、premix 不同。

## 5. 系列狀態與重用（實機）

- `<local-workspace>\series-state\shop-series\state.json` 已記錄 work `music`
  （master sha256 `780937ab…`，music asset sha256 `021eee5c…`、gain −16、ducking、loudnorm、
  premix sha256 `beab9d4f…`）。
- 對真實狀態執行 `resolve_music_bed(from_series=True, series="shop-series")` 成功回傳
  `source=series, source_work_id=music, gain_db=-16, asset sha256=021eee5c…`
  （證據：`music-bed-20261130\evidence-series-reuse.json`）。

使用方式：

```
# 直接用本機資產
python tools/new_work_production.py run --run-dir R --plugins-from <data-dir>/plugins ^
  --music-bed <local-workspace>\series-assets\shop-theme\shop-theme-v1.wav --music-gain-db -16 ^
  --series shop-series

# 重用系列已驗收作品的音樂床與設定
python tools/new_work_production.py run --run-dir R2 --series shop-series --music-from-series

# 無音樂：不給選項即可，行為與舊版相同
python tools/new_work_production.py run --run-dir R3 --plugins-from <data-dir>/plugins
```

## 6. 殘留與限制

1. **音樂質感未經人類試聽**：本輪以客觀量測選件（頻譜平衡、LRA、無 clipping；見 1.2），
   ACE-Step turbo+LM 在此機器的輸出偏暖、低頻占比高（centroid ~348 Hz），是否適合作為
   系列主題仍待耳朵驗收；pipeline 已把 asset/model/授權/混音全部記進 receipt，可替換重跑。
2. **>37 秒的 take 會循環音樂床**：bed 以 `-stream_loop -1` 對齊 timeline，資產尾端有 1.6 秒
   fade-out，接點可能聽得出來；本 probe 19.5 秒未觸發。未來長 take 應使用更長的 bed
   或加入 loop crossfade。
3. **ducking 深度 3.21 dB** 是偏溫和的設定（對白導向短劇）；若未來出現遮蓋，調
   `production/series_music.py` 的 `DUCKING` 常數即可，receipt 會記錄新參數。
4. **無音樂 byte-for-byte 的範圍**：音訊、字幕、loudness 已逐位元相同（第 2.3 節）；
   master MP4 因上游 Blender plugin 重渲染而非 byte 穩定（shot-01），與音樂功能無關。
5. **音樂 bed 不進 repo、不發布**：公開 repo 只含程式、測試與本文件；音訊檔留在
   `<local-workspace>\series-assets\shop-theme\`。`<data-dir>` 未被寫入，既有已驗收母帶未改動。
6. **上游 VoxCPM2 語音的 ASR 可辨識度不足（既有問題）**：本輪以已安裝 ASR 交叉檢核發現，
   連既有 quality-freeze take 的 VoxCPM2 語音都無法被 faster-whisper-small 辨識
   （同批 Microsoft TTS 參考音正常）。此問題先於音樂床存在，本變更既未造成也未修復；
   若要達成「語音可聽懂」的正式驗收，需另案處理 voice.voxcpm2 模型／設定，不在本次邊界內。
   音樂床本身只以 voice-band 能量與 ducking 證實未降低對白。
7. ACE-Step venv 修復是環境層變更（`<models-dir>/ACE-Step-1.5`）；未改模型、未新增 Python 套件、
   未使用雲端媒體服務／ComfyUI／llama.cpp／voai。

## 7. 證據位置

- 資產與 manifest：`<local-workspace>\series-assets\shop-theme\`
- 生成原始檔/log/實驗：`...\shop-theme\work\`（含 `experiment3.log`、`lm-run\`、`manifest.json`）
- probe：`<local-workspace>\new-work-acceptance\music-bed-20261130\`
  （`probe-metrics.json`、`story.json`、`baseline-nomusic\`、`nomusic\`、`music\`、
  `evidence-series-reuse.json`、`evidence-asr.json`）
- 系列狀態：`<local-workspace>\series-state\shop-series\state.json`

## 8. Commit

- 實作與測試：`b91d7e5` "Add deterministic series music-bed mix to new-work pipeline"
  （`production/series_music.py`、`production/auto_producer.py`、`tools/new_work_production.py`、
  `tools/series_state.py`、`tests/test_new_work_production.py`）
- 本文件：接續的 docs commit（見 `git log -- RESULT-music-bed.md`）
