# 硬體資源契約與歷史量測

本文件保留 `production/plugin_resources.py` 的 `EVIDENCE` 來源路徑與 section 1 量測對應。公開原始碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`（2026-11-30）；文件整理：2026-12-02。

**證據層級：2026-11-30 的歷史量測＋目前公開碼的靜態核對。** 本次沒有重跑引擎、量測 GPU、注入 OOM 或完成新的成片驗收。完整原始紀錄已另行保存；本頁省略私人工作路徑、工作識別碼與私人產物位置。

## 1. 歷史量測：資源契約的來源

原量測環境為 Windows 11、Ryzen 7 7700、63.2 GiB RAM、RTX 5070 約 12 GiB VRAM，閒置整卡使用量為 556 MiB。以下保留原紀錄數字，不推定其他機器或其他工作負載會有相同結果。

| 引擎／版本 | 歷史工作負載 | 整卡峰值 VRAM | 峰值增量 VRAM | 峰值程序工作集 | 歷史總時間 |
|---|---|---:|---:|---:|---:|
| voice.voxcpm2 1.1.1 | 單句 TTS、CUDA、timesteps=10；48 kHz、84,480 samples | 6,439 MiB | 5,883 MiB | 10,643 MiB | 34.432 s |
| npr.illustration 1.2.0 | 48 幀單鏡，未附 creative | 556 MiB | 0 MiB，CPU-only | 50 MiB | 0.326 s |
| blender.npr-scene 0.4.0 | 96 幀單鏡，相容快路徑 | 794 MiB | 238 MiB | 590 MiB | 5.958 s |
| asr.faster-whisper 1.0.0 | 1.76 s 語音、CPU int8 small | 556 MiB | 0 MiB，CPU-only | 529 MiB | 2.294 s |
| ACE-Step 1.5 | 8 步、兩段 10 s、48 kHz 立體聲 | 8,288 MiB | 7,732 MiB | 4,897 MiB | 37.073 s |

前四列由 [production/plugin_resources.py](../production/plugin_resources.py) 的 `MEASURED` 引用。ACE-Step 列是歷史對照，不在這份公開基準的 `MEASURED` 預設表內，不能把它當作已有相同準入接線的證明。

原量測以整卡 used VRAM 取樣，間隔約 0.3–0.4 秒；工作集包含映射頁與快取，不等於程序的 private commit。短暫峰值可能漏取，沒有量測功耗、溫度、PCIe 或 swap。

## 2. 目前公開碼如何消費這些數字

[production/plugin_resources.py](../production/plugin_resources.py) 的 `requirement()` 對宣告值與已知量測下限取較大者，並保留 `declared`、`measured`、`under_declared` 與來源說明。含餘裕的目前程式下限為：

| 插件 ID | `vram_gib` | `max_mem_mb` |
|---|---:|---:|
| voice.voxcpm2 | 8.0 | 12,288 |
| npr.illustration | 0.0 | 512 |
| blender.npr-scene | 1.0 | 1,024 |
| asr.faster-whisper | 0.0 | 1,024 |

這些是程式採用的保守下限，與 section 1 的原始峰值不同。舊 voice manifest 曾宣告 4 GiB；目前 `requirement()` 會把這種低報宣告提高到已知下限，因此不能繼續把舊紀錄的「完全沒有防護」當成目前碼的結論。這是原始碼可見的機制，不代表本次已重新跑過引擎驗收。

`preflight()` 依可用 VRAM／RAM 決定是否允許執行，預留 `RESERVE_MIB=1024`。需要 GPU 而讀不到 VRAM 時預設拒絕；CPU 或 offload 路徑需要的 RAM 讀值也不能自行假設。開啟 `offload_to_cpu` 不會免除核心準入檢查。

[production/plugin_registry.py](../production/plugin_registry.py) 使用資源契約作為執行前檢查與 deploy／update 容量判定；[tools/new_work_production.py](../tools/new_work_production.py) 的必要插件檢查對沒有宣告、也沒有已知量測預設的插件拒絕執行。部分舊相容路徑可把缺少宣告記為 advisory，因此不能說所有入口一律採相同嚴格策略。

## 3. 歷史失敗、回收與仍未驗證的範圍

原紀錄報告過兩個 VoxCPM2 逾時情境：3 秒啟動逾時的總耗時為 3.043 秒；20 秒載入中逾時的總耗時為 20.059 秒。原收據記錄程序回收與 VRAM 回到接近基線。這些都是 **2026-11-30 的歷史結果**，本次未重做，也不能保證所有引擎與平台都有相同回收結果。

仍需依目標環境補充的證據：

- 冷啟成本：歷史 voice 每次載入約 27–28 秒；ACE-Step 的冷啟明顯高於純生成時間。是否已改善需新的相同口徑量測。
- OOM 注入、大型模型卸載、多引擎競爭與長時間運行，沒有由本頁證據證明。
- 資源 gate 能證明當下準入條件，不等於整體排程效率、成片品質或硬體自適應閉環已完成。
- 過去某次沒有呼叫某引擎，只描述當次範圍；本頁不新增任何 ComfyUI／llama.cpp 全域禁令。

## 4. 可用的程式契約檢查

現有測試涵蓋宣告驗證、量測下限、缺少讀值、CPU／offload、容量判定與啟動前拒絕：

```powershell
python -m pytest tests/test_plugin_resources.py tests/test_plugin_host.py tests/test_gpu_guard.py -q
```

執行需要 pytest 與相符的平台相依。此處列的是可執行的既有測試入口，沒有附上本次未取得的通過數；測試結果與真實引擎量測要分別記錄。

- [插件契約與執行環境](../docs/development-archive/entries/03-plugin-and-runtime.md)
- [品質、局部修復與可靠性證據](../docs/development-archive/entries/07-quality-and-reliability.md)
- [已取代決策與歷史證據](../docs/development-archive/entries/09-superseded-decisions.md)
