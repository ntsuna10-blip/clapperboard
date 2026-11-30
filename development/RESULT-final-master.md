# RESULT — 最終正式母帶：VoxCPM2 1.1.1 語音＋系列音樂床（LS5/拍板）

日期：2026-11-30（Asia/Taipei）
基準 worktree：`<integrated-worktree>`（分支
`<internal-branch>`；工作前 HEAD `92f8ae0`，clean；`a5a0d62` 之上只有一個
docs commit，production 程式未變）
性質：本機新作母帶製作與驗收；不發布、不建置 release、不公開任何影片或音訊。正式資料只
沿用已安裝的 `voice.voxcpm2 1.1.1`（registry rev 48）與唯讀 plugins 副本；take 未寫入
`<data-dir>`。

## 結論

1. **新 current production master（take1）**：sha256
   `b03b6f513746bcb1bd4a006ce22514826f961574451b82a8f829b1dcec610389`、
   2,079,972 bytes、10.583 s／254 frames（24 fps）、h264 1080×1920 yuv420p bt709、
   aac 48 kHz mono（508,000 samples，完整解碼）；delivery verdict **PASS（9/9 checks）**、
   `formal_completed_verification=PASS`。音軌含系列音樂床（sha256 `021eee5c…`、gain
   −16 dB、voice-keyed sidechain ducking）。
2. **兩支正式 take**（同 spec、同 plugins、同音樂設定）：take1 job
   `nw-20261130-022158-bd67dd`（170.5 s）、take2 job `nw-20261130-022520-2104b3`
   （150.1 s）。4 句 TTS WAV sha256 逐句相同、timeline／shot plan／duration／frames／
   解碼音軌／soundtrack 全部相同；**本次兩支 master MP4 也逐位元相同**（同 sha
   `b03b6f51…`）。依既有證據（Blender 重渲染向來有 byte 級非決定性），本輪**不宣稱**
   一般影片 byte determinism，只記錄本次實測結果。
3. **語音取樣率與時長正常**：4/4 TTS WAV header 48000 Hz、raw 1760／3360／2720／1440 ms
   （修正後約 1/3，不是舊 16 kHz 錯標的 5280／10080／8160／4320）；dialogue window
   shot1 5120/4983 ms、shot2 4160/3954 ms；shot plan 138＋116 frames（basis `planned`，
   導演計畫 5730／4830 ms）。總長 10.583 s，非舊錯標的 28.5 s／41.5 s。
4. **本機 ASR（已安裝 `asr.faster-whisper 1.0.0`，faster-whisper-small、CPU int8）**：
   乾淨 TTS 逐句相似度 **0.667／0.583／1.0／0.4**；交付母帶（含音樂）逐 cue
   **0.667／0.917／0.818／0.182**（整軌 0.675）；同 spec 無音樂 1.1.1 參考 take 逐 cue
   0.667／0.583／1.0／0.6；舊 16 kHz 錯標母帶 143f42ad 整軌 **0.063**、逐 cue **0／0／0／0**。
   對白可由本機 ASR 辨識，音樂床未實質破壞辨識度（差異在 ASR 變異範圍內；line 3 為短句
   幻覺，仍待人類試聽）。未宣稱逐字完美。
5. **音樂床與 ducking**：相對同 timeline 的 1.1.1 無音樂 take，對白空檔 40–250 Hz 能量
   **+34.11 dB**（音樂存在）、cue 窗 +1.63 dB、voice band（250–3500 Hz）cue 僅 +0.43 dB；
   逐句 voice band −0.00／+0.03／+3.76／+2.84 dB。以同一音樂 bus 單獨 render（dry vs 以真實
   對白側鏈 ducked）：cue 段平均衰減 **3.27 dB**（逐句 8.46／4.33／0.04／0.25）、空檔
   0.44 dB、淨 ducking 深度 **2.83 dB**；響度 −18.45 LUFS／true peak −1.48 dBTP
   （無音樂參考 take −18.36 LUFS／−1.49 dBTP，差 −0.09 LU；交付 loudnorm filter 未改，
   verdict PASS）。
6. **品質稽核 81–110（`ls5-anti-slop-110/1`，pipeline 隨 take 重跑產生）**：舊錯標 take
   judgment 17／blocked_by_assets 4／not_applicable 4／measured_support 3／pass 2；新母帶
   judgment 17／blocked 4／**not_applicable 3／measured_support 4**／pass 2。**唯一 verdict
   改變為 #104 罐頭配樂：not_applicable → measured_support**（本機生成系列音樂資產、授權
   MIT、asset sha256、gain 與 ducking 均已記錄）。#101 機械朗讀維持 judgment_required
   （runner 無 prosody 控制），本輪以 ASR 實測補強為可交付的人類試聽前證據。其餘
   judgment／blocked_by_assets 項目未變（故事、表演、物理、場景素材限制）。
7. **作廢紀錄**：`<voice-workdir>-music-final\INVALIDATED.md`（＋`.json`）列出
   11 支 voice.voxcpm2 1.0.0／1.1.0 的 16 kHz 錯標母帶（含 `143f42ad…`、
   `780937ab…`），reason code `VOXCPM2_SAMPLE_RATE_MISLABEL_16K_VS_48K`，全部
   **保留原檔、未刪除、sha256 已核對**。系列狀態中舊 work `music` 已標
   `master_status=rejected`／`invalid_for_delivery=true`；新 work
   `final-master-20261130` 標 `current_valid`。已驗收 P0 母帶 `2e66c6dd…`
   （《慢一格的鐘》，Microsoft TTS 48 kHz）未列入作廢、未改寫、未移動。

## 1. 新母帶證據

| 項目 | take1（current master） | take2 |
|---|---|---|
| run dir | `<voice-workdir>-music-final\take1` | `<voice-workdir>-music-final\take2` |
| job id | `nw-20261130-022158-bd67dd` | `nw-20261130-022520-2104b3` |
| job elapsed | 170.542 s | 150.055 s |
| status／stage | COMPLETED／DONE | COMPLETED／DONE |
| delivery verdict | **PASS 9/9**（video/frames/fps/duration/audio/black/quiet/freeze/color） | **PASS 9/9** |
| formal completed verification | PASS | PASS |
| master sha256 | `b03b6f513746bcb1bd4a006ce22514826f961574451b82a8f829b1dcec610389` | 同左（逐位元相同） |
| master bytes | 2,079,972 | 2,079,972 |
| duration／frames | 10.583 s／254 | 10.583 s／254 |
| video | h264 1080×1920 yuv420p bt709 | 同左 |
| audio | aac 48000 Hz mono、508,000 samples | 同左 |
| delivery-receipt sha256 | `3c4209574167e614a2a037afb76948c10105070986b5720be08d5db130e8310b` | `cbb54e428432a0b23a6acf02929554e7c5d17ed944dc776af428fefd998f2af2` |
| shot plan | 138＋116 frames（planned 5730／4830 ms，basis `planned`） | 同左 |
| dialogue window | shot1 raw 5120／speech 4983；shot2 raw 4160／speech 3954 ms | 同左 |
| TTS WAV（4 句） | 48000 Hz；sha `d9e33081…`／`36d20d1f…`／`c7220323…`／`c53aaa33…` | 逐句相同 |
| 音樂 | asset `021eee5c…`、gain −16 dB、MIT、graph `6a0edfc6…`、premix `4ac5cae2…` | 同左 |
| plugins | voice.voxcpm2 **1.1.1**、npr.illustration 1.2.0、blender.npr-scene 0.4.0、asr.faster-whisper 1.0.0 | 同左 |
| plugin bootstrap | source `<data-dir>/plugins` rev **48**、state sha `9238c9da…`（唯讀複本） | 同左 |

兩支 take 的 story spec sha256 同為
`bd939f8313efe3109ee441e66645140281dbeca134728619cfff8fba8a263530`；director plan／
timeline 逐位元相同。

## 2. ASR 相似度（本機，去標點 SequenceMatcher）

| 對象 | line 0 | line 1 | line 2 | line 3 | 備註 |
|---|---|---|---|---|---|
| 乾淨 TTS（take1／take2 相同） | 0.667 | 0.583 | **1.0** | 0.4 | voice 1.1.1 48 kHz |
| 交付母帶（含音樂）逐 cue | 0.667 | 0.917 | 0.818 | 0.182 | 整軌 0.675；line2 轉錄為簡體（字形差） |
| 1.1.1 無音樂參考 take 逐 cue | 0.667 | 0.583 | 1.0 | 0.6 | 同 spec／同 timeline |
| 舊 16 kHz 錯標母帶 143f42ad | 0.0 | 0.0 | 0.0 | 0.0 | 整軌 0.063（幻覺／無關文字） |

判讀：修正後語音可被本機 ASR 辨識且近似句文；舊錯標母帶完全不可辨識。line 3
（「……下次換我請。」）在含音樂母帶上被轉成無關短句，屬本機 small 模型對短句的幻覺，
列為人類試聽殘餘。

## 3. 品質稽核 81–110

- 產生方式：同一次 formal run 的 `receipt.quality.anti_slop`（schema
  `ls5-anti-slop-110/1`），比較舊錯標 take（quality-freeze 143f42ad receipt）與新母帶。
- 逐項 diff：`<voice-workdir>-music-final\quality-audit-diff-81-110.json`。
- 改善：#104 罐頭配樂 `not_applicable` → `measured_support`（音樂床存在：asset
  sha256／授權／生成模型／gain／sidechain ducking 全記錄）。
- 補強（runner 之外）：#101 機械朗讀仍為 `judgment_required`；本輪以 ASR 實測
  （乾淨 4 句 0.667／0.583／1.0／0.4；含音樂逐 cue 0.667／0.917／0.818／0.182；舊母帶
  0／0／0／0）把「可辨識度」由不可量測提升為有實測證據、仍待人類試聽。
- 其餘：judgment 17（含故事 81–85、表演 88／90、物理 91–95、運鏡 96／97、聲音 101／105、
  剪輯 107／110）、blocked_by_assets 4（86／87／89／100，現裝 internal sample 樣板角色與場景）、
  not_applicable 3（93／103／109）、measured_support 4（98／99／102／104）、pass 2
  （106／108）。

## 4. 作廢與系列狀態

- 作廢清單：`<voice-workdir>-music-final\INVALIDATED.md`／`INVALIDATED.json`；
  11 支 1.0.0／1.1.0 母帶（143f42ad、780937ab、18065acd、1a919acd、65e50ebc、
  702de57e、3a39c300、4d6964d1、4f1e12e7、97fd95ce、9af48e78）全部保留原檔，
  `preserved_files_verified=true`。
- 系列狀態：`<series-state-dir>\shop-series\state.json`
  （更新前備份 `state-before-final-update.json`，sha `800a52b4…`；更新後 sha
  `9906c85a…`）。works：`music`（1.1.0，780937ab）→ rejected／invalid_for_delivery／
  reason `VOXCPM2_SAMPLE_RATE_MISLABEL_16K_VS_48K`／superseded_by
  `final-master-20261130`；`final-master-20261130`（1.1.1，b03b6f51…）→
  `current_valid`，含音樂與交付證據。
- `--music-from-series` 重用路徑已於記錄後重新解析成功（asset sha
  `021eee5c…`、gain −16、source_work_id `final-master-20261130`）；證據
  `<voice-workdir>-music-final\evidence-series-reuse.json`。
- **未觸碰**：已驗收 P0 母帶 `2e66c6dd…`（Microsoft TTS 48 kHz，《慢一格的鐘》）；
  本輪只寫 `<local-workspace>\voice-music-final\`、`<local-workspace>\series-state\shop-series\` 與 repo docs。

## 5. 重現

    python -X utf8 -B tools\new_work_production.py run ^
        --run-dir <voice-workdir>-music-final\take1 ^
        --story <acceptance-workdir>\quality-freeze-20261130-0424\inputs\story_spec.json ^
        --plugins-from <data-dir>/plugins ^
        --music-bed <local-workspace>\series-assets\shop-theme\shop-theme-v1.wav ^
        --music-gain-db -16

（take2 同命令、run-dir 改 `take2`；兩支都成功後以
`tools\series_state.py record --series shop-series --run-dir <take1> --work-id
final-master-20261130` 記錄單一新 work。本輪用 `--music-bed` 是為了讓兩支 take 的
music provenance 完全相同；`--music-from-series` 已另外驗證可解析同一 asset。）

本機驗證腳本（不進 repo，只在 `.local`）：

- `verify_final_master.py` → `verify-final-master.json`（時長、WAV header、determinism、
  music presence／ducking、loudness）
- `asr_final.py` → `asr-final.json`／`asr-final-summary.json`（乾淨 TTS、母帶、舊母帶 ASR）
- `quality_diff.py` → `quality-audit-diff-81-110.json`
- `facts-final.json`（文件用數字）；`INVALIDATED.json`／`inventory-old-masters.json`

## 6. 邊界與殘餘

- 本機 only：無雲端媒體、無公開影片、無 release build；`<data-dir>` 只被讀取
  （plugins 唯讀複本）。
- 未宣稱影片 byte determinism：本次兩支 master 恰好逐位元相同，但既有 Blender 重渲染
  證據顯示跨次可能不同；交付以 sha 收據為準。
- ASR 為 small 模型單一設定，line 3 與部分句字仍有變異；未做人類試聽（本輪僅客觀量測）。
- 響度 −18.45 LUFS 與名目 −14 的差距是既有單趟 loudnorm 在此短內容的結果（無音樂參考
  take 為 −18.36，差 0.09 LU；交付 filter 未改、verdict PASS），非本輪改動。
- 品質稽核 #101／#105／#107／#110 等仍需人類／多模態判斷；#86／#87／#89／#100 受現裝
  樣板角色與場景素材限制。
- P0 母帶 `2e66c6dd…` 的完整 sha 由總控持有；本輪未在其登錄路徑寫入或改寫。
