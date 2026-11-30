# 本地創作能力稽核（工作單 B：本地模型真實自主創作）

日期：2026-11-30（Asia/Taipei）
基準：worktree <integrated-worktree>、分支 <internal-branch>、HEAD 7ba9bef。
工作時 tree 另有多位工作者的未提交變更（plugins-work/voice-voxcpm2-v1.1.1/manifest.json、production/output_sanity.py、production/plugin_registry.py、tools/new_work_production.py、測試等）；本輪只讀，未觸碰、未提交。
範圍：只讀掃描 <models-dir>、Python venv、.runtime、plugin registry；無安裝、無下載、無雲端生成、無 llama.cpp／ComfyUI／voai 呼叫。
證據根：<local-workspace>\probes\hw-adaptive-20261130\（results/ 與 probe 腳本）。

## 結論（B）

否。現行工作單與本輪限制下，沒有可行的本地創作文字模型；B 判定 BLOCKED，不是「已具備、待驗收」。

四層證據同時成立才叫可行，缺一即不可行：

| 層 | 實測結果 | 證據 |
| --- | --- | --- |
| 模型 | 磁碟有具規模的 GGUF 文字 LLM（2.55–18.07 GiB）與 1 個 61.8 GiB MoE 量化；供應鏈掃描 CLEAN | results/gguf-metadata.txt、install.json、<models-dir>\.model-security-cache.sqlite3（33 筆） |
| Runtime | GGUF 唯一可載入者是 llama.cpp；工作單明文禁止重新引入；本機只剩退役殘留 | <runtime-dir>\llm-bench-b12532（CUDA b12532 二進位）、llm-bench-b12532.retired-link-backup（退役指標）、assistant.llama-cpp 插件已退役 |
| 合規 runtime | 有 transformers/torch CUDA venv，但無完整 HF 格式文字模型 | <tools-dir>\ls5-heretic-venv（torch 2.14.1+cu130、transformers 5.24.1、CUDA True）；results/text-models.txt |
| 介面 | 只有雲端 provider（暫停）與 dev-agent CLI（工作單禁止代寫）；無本地文字 provider | tools/new_work_production.py:2717/2957；PROVIDER_CHOICES=(openai,gemini)；assistant.llama-cpp 退役 |

政策依據：development/MAXIMUM-CORE-INTELLIGENCE.md「禁止重新引入 ComfyUI、llama.cpp、voai 及已退役元件」；development/CORE-AUTONOMY-RECONCILIATION.md:404 同旨。
本輪未執行生成的假 probe，也未以固定模板或開發代理輸出冒充自主創作。

## 1. 文字 LLM 候選盤點（只讀 metadata，未載入）

| 路徑 | 架構／量化 | 磁碟 | 授權（GGUF metadata） | 12 GiB VRAM 可行性 | 合規 runtime | 可否產 story spec |
| --- | --- | --- | --- | --- | --- | --- |
| <models-dir>\Qwen3.5-4B-Q4_K_M.gguf | qwen35／Q4_K_M，32 層、262144 ctx、具 chat template | 2.55 GiB | apache-2.0 | 可（權重 2.55 GiB） | 無（GGUF 需 llama.cpp） | 否 |
| <models-dir>\ls5\gemma-4-12b\gemma-4-12b-it-Q4_K_M.gguf | gemma4／Q4_K_M，48 層 | 6.63 GiB | metadata 寫 apache-2.0，但 license link 指向 Gemma 4 官方授權頁 | 可（估算） | 無 | 否 |
| <models-dir>\ibrary\lmstudio-community\gemma-4-E4B-it-GGUF\gemma-4-E4B-it-Q4_K_M.gguf | gemma4／Q4_K_M，42 層 | 4.97 GiB | metadata 未列 license（Gemma 系列） | 可；2026-11-19 同檔（sha 0ffb122c…）曾以 llama.cpp b12532 實測整卡峰值增量 3,342 MiB | 無（且該 runtime 已退役） | 否（需 schema 約束：當時 12 題嚴格契約僅 6/12） |
| <models-dir>\ls5\qwen3.8-27b\Qwen3.8-27B-Q4_K_M.gguf | qwen35／Q4_K_M，64 層 | 18.07 GiB | apache-2.0 | 需 CPU 卸載（未實測） | 無 | 否 |
| <models-dir>\ibrary\unsloth\Qwen3.8-Flash-Next-GGUF\（3 分割） | qwen4exp／UD-IQ1_S，512 experts | 61.8 GiB | other | 實務工作集超出 12 GiB VRAM＋64 GiB RAM 餘量（未驗） | 無 | 否 |
| <models-dir>\DavidAU\…Heretic…-GGUF | 只剩 mmproj（0.86/1.70 GiB），主權重不在盤上 | 不完整 | — | — | — | 否 |
| <models-dir>\bartowski_D\MiMo-V2.6-Distill-Qwen-9B-GGUF | 空目錄（無權重） | — | — | — | — | 否 |

上表五份主權重（含 Flash-Next 分割檔）在 .model-security-cache.sqlite3 均有 verdict=CLEAN 紀錄（verified_at 2026-11-29），但供應鏈乾淨不等於可執行。

## 2. Runtime／介面盤點

| 元件 | 狀態 | 判定 |
| --- | --- | --- |
| llama.cpp b12532（.runtime\llm-bench-b12532\cuda\llama-server.exe 等） | 存在；.runtime\llm-bench-b12532.retired-link-backup 為退役指標 | 工作單明文禁止重新引入／使用 |
| transformers 5.24.1 + torch 2.14.1+cu130（.tools\ls5-heretic-venv，CUDA 可用） | 可載入 HF 格式模型 | 無完整 HF 文字模型可載 |
| vLLM／SGLang／TensorRT-LLM／ollama／LM Studio | 未安裝（Get-Command 全 MISSING） | 不可用；本輪亦不得安裝 |
| assistant.llama-cpp 0.1.0（plugin registry） | 已退役，install／select／recommend 皆拒 | 不可用 |
| agent.external-cli 0.1.0（enabled） | 一次性委派 claude／agy／codex／gemini CLI | 非本地模型；屬開發代理代寫，工作單明禁作自主創作 |
| creative provider（openai／gemini） | --generate-provider 僅此兩者；openai key 先前 401、max_cost=0，本輪未驗 | 付費 API 暫停 |

## 3. 可載入性實測（失敗即證據）

執行：<tools-dir>\ls5-heretic-venv\Scripts\python.exe <local-workspace>\probes\hw-adaptive-20261130\probe_text_models.py（輸出 results/text-models.txt）

| 候選 | 實測 | 結論 |
| --- | --- | --- |
| <models-dir>\ls5\Qwen3-VL-2B-Instruct | 目錄只有 model.safetensors（4.26 GB）；AutoConfig FAILED（無 config.json／model_type）、AutoTokenizer FAILED（無 tokenizer 檔） | 離線不可載入；補檔需下載，本輪禁止 |
| ACE-Step acestep-5Hz-lm-1.7B | 架構 Qwen3Model、310 tensors、無 lm_head | 只能出 hidden state，不能生成 token；且屬 ACE-Step 內部音訊元件 |
| ACE-Step Qwen3-Embedding-0.6B | Qwen3Model（encoder） | 非生成模型 |
| 其餘 safetensors | VoxCPM2（TTS）、faster-whisper、MOSS-TTS、Florence-2、ASR 等 | 非文字創作模型 |

## 4. 既有 story spec 契約與介入點

- Schema：ls5-new-work-story/1，驗證器 tools/new_work_production.py:376 validate_story_spec；必要欄位 title、mode=custom_story、source（kind=provider 或 dev-cli-generated）、characters、settings、shots（beat/purpose）、dialogue。
- 生產入口：tools/new_work_production.py story --generate-provider openai|gemini（build_provider_story_instruction 要求單一 strict JSON；模型只被要求 creative 欄位，schema/mode/source 由 receipt 注入）。--generate 走 generate_story_via_plugin→agent.external-cli，屬 dev-time。
- 要接本地模型，必須新增 provider 或 L2/L3 插件實作（程式變更）；本輪為 docs-only，未做。

## 5. 判定與解鎖條件（需使用者／工作單授權，任一項）

1. 工作單例外：允許使用既有退役 llama.cpp b12532 + 盤上 GGUF（最小新增成本；Qwen3.5-4B 2.55 GiB、Gemma-4-E4B 4.97 GiB 皆可入 12 GiB）。仍須一次 real probe＋schema 驗證；LS4 舊證顯示無 schema 時嚴格 JSON 僅 6/12，需 JSON Schema 約束解碼。
2. 安裝合規 runtime + 下載 HF 格式文字模型（不用 llama.cpp；本輪禁止下載／安裝）。
3. 恢復雲端 provider（目前暫停；本輪未驗金鑰、額度）。

在上述任一解鎖並通過真實 probe、schema 驗證與人工品質核可前，維持 B=BLOCKED，不得宣稱自主創作。

## 6. 證據

- <local-workspace>\probes\hw-adaptive-20261130\results\gguf-metadata.txt（5 份 GGUF metadata 解析）
- <local-workspace>\probes\hw-adaptive-20261130\results\text-models.txt（Qwen3-VL／ACE-Step LM loadability 失敗）
- <local-workspace>\probes\hw-adaptive-20261130\results\install.json（本機 fact、plugin 安裝與檔案 sha256）
- <models-dir>\.model-security-cache.sqlite3（33 筆掃描；上述權重 CLEAN）
- <runtime-dir>\llm-bench-b12532、<runtime-dir>\llm-bench-b12532.retired-link-backup
- development/LOCAL_LLM_ENGINES_20261119.md（LS4 llama.cpp b12532＋Gemma-4-E4B 實測；該 runtime 現已退役）
