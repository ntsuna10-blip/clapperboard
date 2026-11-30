# 硬體自適應證據（工作單 07／13：本機引擎負載、失敗與回收）

日期：2026-11-30（Asia/Taipei）
基準：worktree <integrated-worktree>、HEAD 7ba9bef（工作時另有他人未提交變更，本輪未觸碰）。
範圍：既有已安裝引擎的實測；無雲端、無 ComfyUI／llama.cpp／voai 呼叫、無安裝、無下載。
本機 fact（adaptive_deploy.probe_hardware，results/install.json 內同值）：Ryzen 7 7700（16 邏輯核）、RAM 63.2 GiB、RTX 5070 11.9 GiB（driver 621.40，閒置整卡 556 MiB）、D: 剩 999.83 GiB、Windows 11。
證據根：<local-workspace>\probes\hw-adaptive-20261130\results\。

## 結論（P0 硬體自適應）

已具備：五個本機引擎都能在 12 GiB VRAM／63.2 GiB RAM 內完成現行工作負載；插件逾時會砍整棵子程序樹；結束後 GPU 回到閒置基線（≤ +5 MiB）；未見殘留 adapter／worker／Blender／vox 程序。
需校正（非完成）：voice 宣告 vram_gib=4 與實測增量 5.88 GiB 有落差；npr／blender／asr 無資源宣告；冷啟成本高（voice 每行重載約 27–28 s）；量測口徑與 OOM 注入仍有缺口。判定 **P0 硬體自適應＝部分通過（可運作、需校正宣告與冷啟策略）**。

## 1. 本輪實測（contained probe，命令見第 6 節）

| 引擎／版本 | 動作 | 載入時間 | 推論／渲染 | 總時間 | 峰值 VRAM（整卡／增量） | 峰值程序工作集 | 結束後 VRAM | 證據 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| voice.voxcpm2 1.1.1 | 1 句 TTS、cuda、timesteps=10 | load_s 28.296 | generate_s 2.016（48 kHz、84,480 samples） | 34.432 s | 6,439 MiB／+5,883 MiB | 10,643 MiB | 556 MiB | results/voice.json |
| npr.illustration 1.2.0 | 1 鏡 48 幀、無 creative | 含於總時間 | 0.312 s | 0.326 s | 556 MiB／±0（CPU-only） | 50 MiB | 556 MiB | results/npr.json |
| blender.npr-scene 0.4.0 | 96 幀單鏡（0.3.0 相容快路徑） | 含於總時間 | render_s 5.43 | 5.958 s | 794 MiB／+238 MiB | 590 MiB（單體 Blender 529） | 558 MiB | results/blender.json |
| asr.faster-whisper 1.0.0 | 1.76 s 語音、CPU int8 small | 含於總時間 | 2.287 s | 2.294 s | 556 MiB／±0（CPU-only） | 529 MiB | 556 MiB | results/asr-take2.json |
| ACE-Step 1.5 | 8 步、2×10 s、48 kHz 立體聲 | 冷啟含於 wall 37.073 s | 7.45 s（DiT 1.699、VAE 0.696） | 37.073 s | 8,288 MiB／+7,732 MiB | 4,897 MiB | 558 MiB | results/acestep.json、acestep-run.log |

註：VRAM 為 nvidia-smi 整卡 used（含桌面基線 556 MiB），取樣 0.3–0.4 s；RAM 為 tasklist 工作集總和（含權重 mmap 頁與 torch.compile 快取），非 private commit。

## 2. 既有正式收據（未重跑，僅引用）

| 收據／run | 內容 | 實測 |
| --- | --- | --- |
| <voice-workdir>-music-final\take2（job nw-20261130-022520-2104b3） | 4 句、2 鏡、music bed；delivery verdict PASS | job 150.055 s；AUDIO_PREP 134.218 s（v1.1.1）；KEYFRAMES 1.218 s（npr 1.2.0、254 幀）；CLIPS 12.105 s（blender 0.4.0、254 幀）；ASSEMBLE 1.906 s |
| 同上 per-line | VoxCPM2 每次呼叫 | load_s 27.234–27.562、generate_s 1.657–3.594、每行 32.514–34.300 s |
| <acceptance-workdir>\quality-freeze-20261130-0424（job nw-20261129-202402-5bf5f7） | 4 句、2 鏡、41.5 s 母帶；verdict PASS 9/9 | job 209.46 s；AUDIO_PREP 158.02 s（v1.0.0）；KEYFRAMES 4.305 s（996 幀）；CLIPS 40.724 s（672 幀） |
| RESULT-blender-freeze.md（A/B） | 0.4.0 全長渲染 | 672 幀 render_s 26.22、96 幀路徑 render_s 8.91；兩次重跑 byte-identical；cloned_frames=0；freeze_ratio 0.7916→0.0357 |
| <local-workspace>\series-assets\shop-theme（ACE-Step 1.5） | 44 s 長度請求實驗（DiT-only）；正式素材為 5Hz LM warm 版本 | 生成 elapsed_s 19.77（DiT 2.786、VAE 1.806）；5Hz LM 規劃批次 33.2–42.0 s；LM tokenizer 載入 14.17 s、LLM→cuda 0.79 s、model→cuda 2.01 s、offload LLM 1.21 s |
| development/LOCAL_LLM_ENGINES_20261119.md（已退役 runtime） | llama.cpp b12532＋Gemma-4-E4B Q4_K_M（sha 0ffb122c…） | CUDA 12 題批次 2.850 s、整卡峰值增量 3,342 MiB；該 runtime 現已禁用，僅作歷史對照 |

## 3. 失敗、逾時與回收

| 情境 | 實測 | 證據 |
| --- | --- | --- |
| 插件逾時（3 s，VoxCPM2 adapter 啟動期） | failure=timeout、總 3.043 s；無殘留子程序；GPU 556 MiB | results/timeout-cleanup.json |
| 插件逾時（20 s，VoxCPM2 模型載入中） | failure=timeout、總 20.059 s；1／3／6／10 s 快照皆無 adapter／worker cmdline；GPU 556–561 MiB（基線 556） | results/timeout-midload.json |
| 失敗分類 | test_plugin_host 8 passed、test_gpu_guard 4 passed（timeout、nonzero_exit、protocol_error、oversized_response、env 隔離、VRAM_LIMIT／GPU_BUSY／QUIET_HOURS admission） | results/pytest-reliability.log（12 passed in 2.76 s） |
| 取消／控制 | test_auto_producer_safe_control＋test_plugin_control_modes 19 passed | results/pytest-cancel-control.log（19 passed in 2.10 s） |
| 全程結束後掃描 | nvidia-smi compute apps 只有桌面程序；無 adapter.py／worker.py／blender／voxcpm cmdline；無 llama／comfy／voai 程序 | 第 6 節命令 |
| OOM | 本輪未注入 OOM；ACE-Step 自身在 offload_to_cpu=True 時跳過 VRAM pre-flight（日誌實證：「VRAM pre-flight: skipping check (offload_to_cpu=True, models loaded one-at-a-time)」） | acestep-run.log／既有 experiment3.log |

## 4. 缺口（明確阻擋）

1. voice.voxcpm2 manifest 宣告 requires.vram_gib=4，但實測增量 5,883 MiB（+47%）；以 4 GiB 做 admission 會低估。需改宣告或加實測 headroom。
2. npr.illustration／blender.npr-scene／asr.faster-whisper 無 requires 資源宣告；插件層無 VRAM 前置檢查（npr／asr 為 CPU-only、blender 只用約 0.24 GiB，尚無事故，但無防護）。
3. 冷啟成本：voice 每次呼叫重載模型 27–28 s（take2 四行 134.2 s，佔 job 150.1 s 的 89%）；ACE-Step 冷啟約 30 s（wall 37.1 s 減生成 7.45 s）。排程與軟體租約需計入。
4. 量測口徑：VRAM 為整卡 used 且 0.3–0.4 s 取樣；RAM 為工作集非 commit；未量功耗、溫度、PCIe、swap。峰值可能低估。
5. 無 OOM 注入與 27B／61.8 GiB 大模型卸載實測；B 案候選的 VRAM 可行性只有檔案大小與舊證推算，非本輪量測。

## 5. 判定

- 既有製片路徑（voice／npr／blender／asr／music）在 RTX 5070 12 GiB＋64 GiB RAM 上可運作，失敗可分類、逾時可回收、GPU 可回基線 → P0 硬體自適應「可運作」。
- 宣告與實測落差、冷啟成本、量測口徑未收斂 → 不得宣稱「已完成硬體自適應」；需先修 4 GiB→實測值落差與 cold-start 策略，再談自適應調度閉環。

## 6. 重現命令

    python <local-workspace>\probes\hw-adaptive-20261130\probe_engines.py
    python <local-workspace>\probes\hw-adaptive-20261130\probe_asr_take2.py
    python <local-workspace>\probes\hw-adaptive-20261130\probe_timeout_midload.py
    python <local-workspace>\probes\hw-adaptive-20261130\run_acestep_probe.py
    python -m pytest tests/test_plugin_host.py tests/test_gpu_guard.py -q
    python -m pytest tests/test_auto_producer_safe_control.py tests/test_plugin_control_modes.py -q
    nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader

## 7. 證據

- results/summary.json、voice.json、npr.json、blender.json、asr.json、asr-take2.json、acestep.json、acestep-run.log
- results/timeout-cleanup.json、timeout-midload.json
- results/pytest-reliability.log、pytest-cancel-control.log
- results/install.json（本機 fact、plugin 檔案 sha256）
- <voice-workdir>-music-final\take2\receipt.json
- <acceptance-workdir>\quality-freeze-20261130-0424\evidence\stages.json
- <local-workspace>\series-assets\shop-theme\manifest.json、work\generation-result.json、work\experiment3.log
- development/RESULT-blender-freeze.md（repo 內既有 A/B 收據）
