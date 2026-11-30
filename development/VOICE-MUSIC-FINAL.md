# VOICE-MUSIC-FINAL — VoxCPM2 1.1.1＋系列音樂床最終母帶驗證（LS5/拍板）

日期：2026-11-30（Asia/Taipei）
基準：`<integrated-worktree>`
分支 `<internal-branch>`，工作前 HEAD `92f8ae0`（clean；`a5a0d62`
之上只有一個 docs commit）。本輪**未修改 production 程式**；只跑既有 new-work 產線、
寫本機證據與 docs。
性質：本機製作／驗收；無雲端媒體、無公開影片、無 release build。

## 目的

在 voice.voxcpm2 1.1.1（取樣率錯標修正）安裝於正式資料後，產生「可交付的新作母帶」：

1. 兩支同 spec、同 plugins 的正式 new-work take，ASSEMBLE 使用系列音樂床
   （`--music-bed`、gain −16 dB）。
2. 核對語音 WAV 48 kHz、時長回到約 10.6 s、ASR 可辨識、delivery verdict PASS、
   音樂存在與 ducking 正常、兩支 take 的 TTS／shot plan／duration 完全相同。
3. 以 take1 作為 current production master；舊 1.0.0／1.1.0 16 kHz 錯標母帶列作廢
   （保留原檔）；系列狀態記錄新 work 並標舊 work rejected。
4. 重跑 81–110 品質稽核並比對改善／剩餘項目。

## 輸入與環境

| 項目 | 值 |
|---|---|
| story spec | `<acceptance-workdir>\quality-freeze-20261130-0424\inputs\story_spec.json`，sha256 `bd939f8313efe3109ee441e66645140281dbeca134728619cfff8fba8a263530`（4 句、2 鏡） |
| 音樂資產 | `<local-workspace>\series-assets\shop-theme\shop-theme-v1.wav`，sha256 `021eee5c866608d5685e7592faa790f331ee22d98d33b736d3f600aa9c01e899`、pcm_s24le 48 kHz 2ch 37.0 s、授權 MIT、ACE-Step 1.5 生成；manifest `<local-workspace>\series-assets\shop-theme\manifest.json` |
| 正式 plugins | `<data-dir>/plugins`，registry revision **48**、state sha `9238c9dab2141ca25511f200f4746f134907b629e26d778102e4ec52b9349922`；take 只使用唯讀複本 |
| voice | `voice.voxcpm2 1.1.1`（entry `13e53a16…`、worker `568d96ae…`、manifest `67e0bee0…`）；device cuda、timesteps 10 |
| 其他 plugins | npr.illustration 1.2.0、blender.npr-scene 0.4.0、asr.faster-whisper 1.0.0 |
| python | `python` 3.14.10 |
| ffmpeg | `<runtime-dir>\ffmpeg-9.0.2-btbn\ffmpeg-n9.0.2-49-gc179411bbb-win64-gpl-shared-9.0\bin\ffmpeg.exe`（pinned，media_runtime 解析） |
| GPU | NVIDIA GeForce RTX 5070 12 GB（driver 621.40） |

## 執行

    python -X utf8 -B tools\new_work_production.py run ^
        --run-dir <voice-workdir>-music-final\take1 ^
        --story <acceptance-workdir>\quality-freeze-20261130-0424\inputs\story_spec.json ^
        --plugins-from <data-dir>/plugins ^
        --music-bed <local-workspace>\series-assets\shop-theme\shop-theme-v1.wav ^
        --music-gain-db -16

take2 同命令（run-dir 改 `take2`），於 take1 完成後序列執行（避免 GPU 爭用）。
ASSEMBLE executor 為 `production.auto_producer.assemble_music_bed`（單一
deterministic ffmpeg filter_complex：music bed highpass 100 Hz → gain −16 dB →
voice-keyed `sidechaincompress` → 與 voice bus 混音 → 既有
`loudnorm=I=-14:TP=-1.5:LRA=11`）。

| take | run dir | job id | elapsed | 結果 |
|---|---|---|---|---|
| take1（current master） | `<voice-workdir>-music-final\take1` | `nw-20261130-022158-bd67dd` | 170.542 s | COMPLETED／DONE，verdict PASS 9/9 |
| take2 | `<voice-workdir>-music-final\take2` | `nw-20261130-022520-2104b3` | 150.055 s | COMPLETED／DONE，verdict PASS 9/9 |

## 驗證結果

### 1. 語音取樣率與時長

- TTS WAV header：4/4 為 **48000 Hz**、mono、16-bit；raw／speech 為
  1760／1741、3360／3242、2720／2644、1440／1310 ms（與 `RESULT-voice-rate-fix.md`
  的 1.1.1 probe 完全一致）。
- master 10.583 s／254 frames（24 fps）；shot frames 138＋116、basis `planned`
  （導演計畫 5730／4830 ms）；dialogue window shot1 raw 5120／speech 4983、
  shot2 raw 4160／speech 3954 ms。舊 16 kHz 錯標同 spec 為 28.5／41.5 s
  （對白窗被放大 3 倍），本輪已回到正常。
- 交付 audio stream：aac 48 kHz mono、508,000 samples、完整解碼。

### 2. 兩支 take 決定性

| 比較項 | 結果 |
|---|---|
| story spec sha256 | 相同（同輸入） |
| director plan／timeline sha256 | 相同 |
| TTS WAV 4 句 sha256 | 逐句相同 |
| TTS rate／raw_ms／speech_ms／seed | 相同 |
| shot plan／duration／frames | 相同（138＋116／10.583 s／254） |
| 解碼音軌 sha256 | 相同 |
| soundtrack（混音後 pre-encode）sha256 | 相同（`4ac5cae2…` premix） |
| master MP4 sha256 | **本次相同**（`b03b6f51…`，2,079,972 bytes） |
| delivery verdict | 兩支皆 PASS 9/9 |

本次 master 逐位元相同是實測結果；既有證據顯示 Blender 重渲染跨次可能有 byte 級差異，
因此**不宣稱**一般性的影片 byte determinism，也不以此作為驗收前提。

### 3. 音樂存在與 ducking

以同 spec、同 timeline 的 1.1.1 無音樂正式 take（`<voice-workdir>-rate-fix\formal\take1`，
master `db219fc3…`）為對照：

| 指標 | 無音樂 | 含音樂 take1 |
|---|---|---|
| 40–250 Hz 對白空檔能量 | — | **+34.11 dB**（相對無音樂） |
| 40–250 Hz cue 窗能量 | — | +1.63 dB |
| voice band 250–3500 Hz cue 窗 | — | +0.43 dB（逐句 −0.00／+0.03／+3.76／+2.84） |
| voice band SNR（cue vs 空檔） | 53.50 dB | 17.79 dB（空檔有音樂，預期下降） |
| 整合響度／true peak | −18.36 LUFS／−1.49 dBTP | −18.45 LUFS／−1.48 dBTP |

Ducking 量測（同一音樂 bus 單獨 render 兩次：dry 無壓縮 vs 以真實對白 bus 側鏈
`sidechaincompress`；衰減＝20log10(rms_dry/rms_ducked)）：

- cue 段平均衰減 **3.27 dB**（逐句 8.46／4.33／0.04／0.25 dB）、空檔 0.44 dB、
  淨 ducking 深度 **2.83 dB**。
- 音樂在對白段落被壓低、空檔保有音樂；對白未被衰減（voice band cue 差 +0.43 dB）。

### 4. ASR 可辨識度（已安裝 asr.faster-whisper 1.0.0，small、CPU int8）

逐音檔轉錄、去標點後 SequenceMatcher：

| 對象 | line 0 | line 1 | line 2 | line 3 |
|---|---|---|---|---|
| 乾淨 TTS（take1＝take2） | 0.667 | 0.583 | 1.0 | 0.4 |
| 含音樂 master 逐 cue | 0.667 | 0.917 | 0.818 | 0.182 |
| 1.1.1 無音樂參考 take 逐 cue | 0.667 | 0.583 | 1.0 | 0.6 |
| 舊 16 kHz 錯標 master 143f42ad | 0.0 | 0.0 | 0.0 | 0.0（整軌 0.063） |

結論：48 kHz 修正語音可被本機 ASR 辨識且近似句文；音樂床沒有實質破壞辨識度
（含音樂逐 cue 與乾淨／無音樂差異在 ASR 變異範圍）；舊錯標母帶完全不可辨識。
line 3 為短句，small 模型在含音樂母帶出現幻覺，列人類試聽殘餘。

### 5. 品質稽核 81–110

pipeline 的 `receipt.quality.anti_slop`（`ls5-anti-slop-110/1`）隨 take 重跑：

| 來源 | judgment | blocked_by_assets | not_applicable | measured_support | pass |
|---|---|---|---|---|---|
| 舊錯標 take（143f42ad receipt） | 17 | 4 | 4 | 3 | 2 |
| 新母帶（b03b6f51 receipt） | 17 | 4 | **3** | **4** | 2 |

- 唯一 verdict 改變：**#104 罐頭配樂 not_applicable → measured_support**。
- #101 機械朗讀維持 judgment_required（runner 無 prosody 控制）；本輪 ASR 實測補強
  「可辨識度」證據。
- 其餘維持：故事 81–85、表演 88／90、物理 91–95、運鏡 96／97、聲音 105、剪輯
  107／110 為 judgment_required；86／87／89／100 為 blocked_by_assets；93／103／109
  not_applicable；98／99／102 measured_support；106／108 pass。
- 逐項差：`<voice-workdir>-music-final\quality-audit-diff-81-110.json`。

### 6. 系列狀態與 music 重用

- take1 完成後以
  `python tools\series_state.py record --series shop-series --run-dir <take1> --work-id final-master-20261130`
  記錄新 work（state 更新前備份 `state-before-final-update.json`，sha
  `800a52b4…`；更新後 sha `9906c85a…`）。
- 舊 work `music`（1.1.0、master `780937ab…`）標
  `master_status=rejected`、`invalid_for_delivery=true`、
  `invalidation_reason=VOXCPM2_SAMPLE_RATE_MISLABEL_16K_VS_48K`、
  `superseded_by=final-master-20261130`、`preserved_on_disk=true`。
- 記錄後以唯讀方式重跑 `resolve_music_bed(--music-from-series)`：解析到
  asset `021eee5c…`、gain −16 dB、source_work_id `final-master-20261130`
  （證據 `evidence-series-reuse.json`），確認系列重用路徑正常。

## 本機證據檔案

| 檔案 | 內容 |
|---|---|
| `<voice-workdir>-music-final\verify-final-master.json` | 兩支 take、baseline、舊母帶、master／audio／timeline、兩 take 比較、music presence、ducking |
| `...\asr-final.json`、`...\asr-final-summary.json` | 乾淨 TTS／母帶／舊母帶 ASR 全文與相似度 |
| `...\quality-audit-diff-81-110.json` | 舊 vs 新 81–110 verdict 與 evidence diff |
| `...\INVALIDATED.md`、`...\INVALIDATED.json` | 11 支 16 kHz 錯標母帶作廢清單（保留原檔、sha256 核對） |
| `...\inventory-old-masters.json` | `<local-workspace>\new-work-acceptance` 舊母帶盤點 |
| `...\evidence-series-reuse.json` | 系列狀態與 `--music-from-series` 解析結果 |
| `...\facts-final.json` | 文件引用的逐項數字 |
| 同目錄 `verify_final_master.py`、`asr_final.py`、`quality_diff.py`、`collect_facts.py` | 重跑用驗證腳本（不進 repo） |

## 邊界

- 本機 only；無雲端媒體、無公開影片、無 release／app 發布。
- `<data-dir>` 未被 take 寫入；正式 plugins 以唯讀複本進 run dir。
- 不刪除、不改寫舊母帶；已驗收 P0 母帶 `2e66c6dd…`（Microsoft TTS 48 kHz）
  未列入作廢也未改寫。
- 未宣稱影片 byte determinism；未宣稱 ASR 逐字完美；未做人類試聽（本輪只做客觀量測）。
