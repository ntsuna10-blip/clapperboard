# 拍板 Clapperboard

拍板（Clapperboard）是 Windows 上的本機短劇製作工作室，以 SQLite 保存製作任務、原操作 ID 與交付收據，讓同一項製作可由工作室介面、CLI 或 MCP 接續查詢。後端只綁定 loopback，預設不連外。

本 repository 是 **Clapperboard 2.4.3 的公開原始碼**（公開原始碼 commit 860cb21；目前發行二進位為 2.4.3-release-20261201x，建置來源 860cb21），採 GNU GPL-3.0-only，著作權人為林宏達。可直接安裝的自含可攜發行包（內附 CPython、固定版本 wheels、FFmpeg 子集，以及 npr.illustration 1.2.0、blender.npr-scene 0.4.0、voice.voxcpm2 1.1.1（source-only，外部模型/runtime）能力插件）在 GitHub Releases 提供，不包含在此 git tree 中。

## 這是什麼

- Windows 本機短劇製作工作區：任務佇列、原操作 ID、交付收據、成片庫、資源與服務狀態、每日目標。
- 十語介面（zh-Hant-TW、en、zh-Hans、ja、ko、id、pt-BR、de、ru、fr），離線可完成首次啟動與基本追蹤。
- 插件中心：安裝、啟用、更新、回滾與移除本機插件；插件宿主在獨立行程以一次 JSON 收送執行。
- 安全控制：階段邊界的暫停／取消、鎖定產物不中斷整批、creative card 綁定與 A/B 證據。
- 可選的本機、雲端或混合模式；模型、ComfyUI、llama.cpp 與外部服務由使用者自行安裝與授權。
- 公開原始碼包含應用程式碼、測試、i18n 工具、發行工具鏈紀錄與開發紀錄。開發紀錄見 [docs/development-archive/README.md](docs/development-archive/README.md)。

## 這不是什麼

- 不是模型、LoRA、聲線、字型、影片、音樂、素材或頻道資料的散布。repository 不含權重、媒體與私人製作產物。
- 不是私人產線、私有故事正典、鎖定對白表或內部工作紀錄的公開；這些內容不在此 repository，也不在發行包。
- 不是 SaaS 或遠端服務。應用程式後端只綁 loopback；對外生成與發布依各外部服務的授權與費用條款。
- 不是可完全離線生成影片的工具。基本工作室與追蹤可用；生成與發布需要使用者自備的模型、引擎與服務。

## 安裝（可攜發行 ZIP）

需求：Windows 10/11 x64、本機瀏覽器。安裝不需要系統管理員權限、不需要預先安裝 Python，安裝時也不需要網路。

1. 從 [GitHub Releases](https://github.com/ntsuna10-blip/clapperboard/releases) 下載對應版本的 clapperboard-2.4.3-<build-id>.zip 與 .sha256。
2. 在同一個 PowerShell 視窗核對 SHA-256（Windows 內建）：
    Get-FileHash .\clapperboard-2.4.3-<build-id>.zip -Algorithm SHA256
    Get-Content .\clapperboard-2.4.3-<build-id>.zip.sha256
3. 解壓縮到任意目錄，執行 Install.cmd。預設安裝根為 %LOCALAPPDATA%\Clapperboard；可傳入其他路徑。
4. 從安裝根執行 Start.cmd，瀏覽器會開啟 loopback 位址；關閉該次後端即可停止。
5. 移除程式使用 Uninstall.cmd；資料預設保留，--purge 才刪除資料。

升級與回滾使用 update.cmd；資料目錄不會被更新或回滾覆寫。環境變數 LS5_ROOT、LS5_DATA_DIR、LS5_RUNTIME_DIR、LS5_MODEL_DIR、LS5_STUDIO_PORT、LS5_NO_BROWSER 為選用覆寫。

發行 ZIP 另含可選的 **npr.illustration 1.2.0、blender.npr-scene 0.4.0、voice.voxcpm2 1.1.1** 能力插件，以執行期資料安裝於安裝根的 data/plugins（依各插件 manifest 的 GPL-3.0-only 授權與作者標示）。voice.voxcpm2 為 source-only，需自行提供 VoxCPM2 模型與 runtime，並設定 LS5_VOX_PYTHON、LS5_VOX_MODEL。此 repository 只包含插件宿主、registry、dependency planning、dispatch、recommendation 與 capability catalog，不含模型權重。

## 從原始碼執行（開發者）

需求：Windows x64、64 位元 CPython 3.14、Git。在 repository 根目錄：

    py -3.14 -X utf8 -m venv .venv
    .\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements-dev.txt
    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p "test_*.py"

- 套件鎖定版本見 [requirements-lock.txt](requirements-lock.txt)，開發用依賴見 [requirements-dev.txt](requirements-dev.txt)。
- 十語目錄驗證：.\.venv\Scripts\python.exe -X utf8 tools/i18n/extract.py --check 與 tools/i18n/check.py。
- 開發紀錄與其驗證工具：python tools/check_development_archive.py（需要 git 歷史；公開匯出 repo 會把內部 commit 標記為來源註記）。
- 前端 API 契約盤點見 [docs/FRONTEND-API-CONTRACT.md](docs/FRONTEND-API-CONTRACT.md)；發行工具鏈紀錄與限制見 [tools/release/README.md](tools/release/README.md)。

## 驗證狀態（截至 2026-11-30，誠實列出）

- **2.4.3 mainline VoxCPM2 voice release**（binary 2.4.3-release-20261201x，ZIP SHA-256 8a4118e01df03d3afb1a7f98d6c0f24d6132d5fae03333d38a9d4a5861a21cb9、114,588,421 bytes）：正式排程可用 ggml-org mainline llama-tts 與官方 HF 轉出的 VoxCPM2 GGUF 配音；角色參考音、seed、導演鎖定時間軸保留。作業 nw-20261130-114008-87ec05，operation b40cd15c-c9e0-4d83-88ce-d02a210d4ae1、usage 411/326、master 5ed75de6...（9/9 PASS、voice pass）。Python/omni 備援未退役。
- **2.4.2 Studio DeepSeek UI release**（binary 2.4.2-release-20261201w，ZIP SHA-256 678e7f2dd50b85f8ec2d0030925d047f9928659bcc99af283998922840853fba、114,587,974 bytes）：補齊 Studio DeepSeek 服務列、模型選擇、憑證狀態與 assist 選項；沿用 v2.4.1 導演鎖定母帶與 DeepSeek 收據，未重做核心驗收。
- **2.4.1 director-locked timeline release**（binary 2.4.1-release-20261201v，ZIP SHA-256 f5d1b31b685c42031903d8937d1a820a43a6a240d212c7497496e0f5d054937f、114,586,312 bytes）：退役 max(plan, dialogue-window)；導演計畫為硬時間軸，語音超窗即 fail closed，不再延長鏡頭。正式排程作業 nw-20261130-110324-38a421 以 deepseek-flash 完成，operation bd2d6357-abfe-47a7-aa38-ab1c48e9fb50、usage 411/352、master 4420ed14...；導演鎖定 109/95/102 frames，dialogue 90/90/90 frames，verdict 9/9 PASS、voice pass。
- **2.4.0 DeepSeek formal-provider release**（來源 commit 860cb21；binary 2.4.0-release-20261201u，ZIP SHA-256 19695045f96490101f10e4fac1213f2122f702b20437e201a5877fea8c6311e2、114,586,092 bytes）：Windows Credential Manager 保存 DeepSeek API Key，shot_assist／new_work／Windows 正式排程共用 deepseek provider；正式排程作業 nw-20261130-104752-425e4b 以 deepseek-flash 完成，operation c4705232-e56d-4fb4-a7cf-6165174b5ba9、usage 411/392、master a397b20b...（11.25s/270f/1080x1920，verdict 9/9 PASS、voice pass）。Bonsai 27B 本地能力保留；已知時間軸限制：本輪仍為 planned 56/69→90 frames，導演鎖定語音適配待下一 P0。
- **2.3.0 packaged formal-entry release**（來源 commit 860cb21；binary 2.3.0-release-20261201t，ZIP SHA-256 3bf68e2831233e7e1bc8ed85f0e485e6af38357ba45a70ac7c49b67e24952f25、114,584,481 bytes）：正式打包入口 tools/Scheduled-Production.cmd 改用內附 runtime 與 install-root data，scheduled_production 的 local-llama-cpp 路由會正確解析 data/plugins；並補齊 daily/new_work/series_state、director 模組與 local_writing。正式排程作業 nw-20261130-090228-7274c6 以 Bonsai 27B CPU profile 完成，model operation 3d324080-fe17-41b6-9aec-adec24c3a993，master 9c899ebe...（11.25s/270f/1080x1920，verdict 9/9 PASS、voice pass）；時間軸 56/56/56→90/90/90 frames。Build gates 全 PASS、privacy 0。
- **2.2.2 Bonsai CPU fallback release**（來源 commit 860cb21；binary 2.2.2-release-20261201s，ZIP SHA-256 111635fdc84837b6911a7ecc004a36c2fbf8ecedcd39174431bc7c600a209fcd、114,452,681 bytes）：Bonsai 2.5 27B PTQ1_0 MTP 成為正式主用模型；GPU admission 不足時新增同模型 CPU inference profile，Qwen3.5-4B 仍為備援。正式排程作業 nw-20261130-084439-6b02b3 以 Bonsai CPU 完成，model operation 6fe62f85-8273-46ff-9eed-2a05b1dac1f3，master b59c65cd...（11.25s/270f/1080x1920，verdict 9/9 PASS、voice pass）；時間軸 69/56/39→90/90/90 frames。Build gates 全 PASS、privacy 0。
- **2.2.1 model-selection release**（來源 commit 860cb21；binary 2.2.1-release-20261201r，ZIP SHA-256 ddd0587248a3df6b05b392ffd4c69a21833c2b10ae7210f4a8ba2a4de7f39f81、114,448,223 bytes）：正式 local provider 調整為 Bonsai 2.5 27B PTQ1_0 MTP 主用、Qwen3.5-4B 備援；本輪因 GPU 可用餘量不足 Bonsai（free < 8500 MiB），由 host admission 自動回退 Qwen，正式排程作業 nw-20261130-083613-f0989e 完成，master f097bfec...（11.25s/270f/1080x1920，verdict 9/9 PASS、voice pass）。時間軸依語音由 39/43/39 擴至 90/90/90 frames，未加速、未截斷。Build gates 全 PASS、privacy 0。
- **2.2.0 local creation & voice timeline release**（來源 commit 860cb21；binary 2.2.0-release-20261201q，ZIP SHA-256 4949cf52e89d2401095515ef371df59ae0aa90b399f7955971705a13d3094809、114,448,223 bytes、2111 members）：新增 local-llama-cpp provider（llama.cpp + Qwen3.5-4B / Ternary Bonsai 2.5 27B，按需載入、loopback、host admission）、voice/shot timeline 自適應（依實測對話窗口擴張鏡頭 frames；不加速、不截斷）、公開 capability catalog 恢復 llama.cpp 可選能力、voice.voxcpm2 1.1.1 source-only plugin bundled。Build gates：i18n/docs/client/extract/placeholder、runtime imports、ffmpeg/ffprobe、bundled plugin install、capability catalog、privacy marker 0 hits、ZIP integrity 全數通過。正式排程 local 母帶：nw-20261130-081123-8dd327（master 81fbdd9058d3f78841479f48c413f29b1fe1fb06284f4736217e2d9137a23d67，7.5s/180f/1080x1920，verdict 9/9 PASS、voice pass）。乾淨 Windows 另行驗收、不阻擋本版。證據見 RELEASE-NOTES-2.2.0.md 與 development/ACCEPTANCE-2.2.0.md。


- 2.1.9 candidate o 驗收（source-only docs 更新至 f11d62a；binary 仍為 2.1.9-release-20261201p）：100/100 dev-env、0 產品/harness 缺陷；plugin ecosystem 9 PASS/1 PARTIAL/0 FAIL（real multi-plugin run 母帶 c7a53414...，16k gate FAIL/48k PASS，retired rejection）；R1 content-pack cut_ms 修正僅 dev tool、未進 payload。證據見 development/ACCEPTANCE-100-v218.md、development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md、development/RESULT-content-pack-clamp.md。

- Source-only 更新（f11d62a，binary 仍為 2.1.9）：voice plugin 1.1.1 修正 sample rate 為模型輸出的 48 kHz；以 1.0.0/1.1.0 產生的舊 new-work masters 因 16 kHz label 對交付無效（11 個保留、未刪除）；新有效母帶 b03b6f51...（10.583s，PASS 9/9）。整合 MAXIMUM CORE INTELLIGENCE 工作單與 plugin/core reconciliation 報告。voice plugin 仍 source-only、未 bundle；ZIP 現為 2.1.9-release-20261201p（3467ad76...）。

- v2.1.9 candidate k 100 輪 dev-env Studio UI 驗收：100 PASS / 0 FAIL / 0 BLOCKED，0 個產品與 harness 缺陷（dev-env，不是乾淨 Windows；報告 development/ACCEPTANCE-100-v214.md）。
- 兩個 bundled plugins（npr.illustration 1.2.0、blender.npr-scene 0.4.0）皆已驗證；update/rollback metadata R1–R4 已修。
- 安裝器 crash-window hardening 已納入（detection／staging marker／fail-closed），但 **crash-safety 仍為 HOLD**：persistent journal、recover 流程、plugin transaction、fsync ordering 尚未完成；不得宣稱 crash-safe。
- CREATIVE：local-llama-cpp provider 已可用（需本機模型/引擎，按需載入）；雲端 provider 仍依授權金鑰與 max_cost。AUTONOMY 仍為 prepared（runner 不會自行建立新排程）。


- 內附插件真實 render 驗收（v2.1.9 assets）：
  - npr.illustration 1.2.0：真實 render PASS，deterministic 96 frames，0.5 s，360x640。
  - blender.npr-scene 0.4.0：以真實 Blender 5.3 render PASS，96 frames，540x960，BT.709/tv，deterministic，5.3–5.4 s；沒有 Blender 時 fail-closed。
- v2.1.2 → v2.1.9 UPDATE／ROLLBACK 驗收：PASS 117/117，留下 4 個 low-severity residual：R1 update 後 metadata product_version/build_id 未刷新；R2 root MANIFEST 未替換，verify 只覆蓋 baseline；R3 install.json 的 bundled_plugins 未列入新安裝的 blender；R4 rollback 未寫 receipt。

證據見 [development/BUNDLED-PLUGIN-ACCEPTANCE.md](development/BUNDLED-PLUGIN-ACCEPTANCE.md) 與 [development/UPDATE-ROLLBACK-ACCEPTANCE.md](development/UPDATE-ROLLBACK-ACCEPTANCE.md)。

- 系列延續（source-only）：tools/series_state.py 提供 deterministic 系列狀態、anti-formula（3-gram／title／structure）檢查、cast/props continuity 警告與前作 style/voice 重用；new_work_production.py 以 --series/--state-root/--reuse-from/--allow-similar/--similarity-threshold/--allow-new-character 接線。每一部作品可成為下一部的基礎；未改 app payload、未建立排程、未發布。已驗證：重複故事 exit 2（title_repeat + similarity 1.0 + structure）、不同故事 similarity 0.0197 通過、結構重複被擋、--allow-similar override 有記錄、前作 style sha b5594c83 與 staged director_plan/creative_binding 相符；39 個 focused tests 通過。證據見 [development/SERIES-CONTINUITY-EVIDENCE.md](development/SERIES-CONTINUITY-EVIDENCE.md)。

- CREATIVE／AUTONOMY：創作文本 provider 整合已備妥（tools/new_work_production.py --generate-provider openai|gemini 沿用既有 provider settings／WritingAssistance；tools/daily_production.py 為每日 runner，未建立排程）。目前仍為 CREATIVE_BLOCKED：max_cost=0、本機儲存的 OpenAI 金鑰無效；解鎖條件是有效且授權的 OpenAI/Gemini 金鑰 + max_cost 高於單次執行估價。證據見 [development/CREATIVE-PROVIDER-EVIDENCE.md](development/CREATIVE-PROVIDER-EVIDENCE.md)。

- candidate i 100 輪 dev-env Studio UI 驗收：100 PASS / 0 FAIL / 0 BLOCKED，0 個產品缺陷（dev-env，不是乾淨 Windows；報告見 development/ACCEPTANCE-100-i.md）。目前發行二進位仍為 v2.1.9（2.1.9-release-20261201p），本次只更新公開原始碼。
- blender.npr-scene 0.4.0（source-only，未進發行包）：控制 A/B 的 freeze_ratio 由 0.7902 降至 0.0522，新 take 母帶 143f42ad…（41.5s，9/9 verdict）。

已驗證：
- 版本 2.1.9 / candidate o（來源 f11d62a；ZIP SHA-256 3467ad76...、114,437,212 bytes、2106 members；payload 223 = 214 selected + npr 1.2.0 + blender 0.4.0）：MAXIMUM CORE INTELLIGENCE 首發（capability catalog 52 entries/10 retired、deterministic discovery/fallback、plugin effectiveness ledger、plugin-centre evidence UI 十語 1500 keys、L0/L1 content-pack loader + content.ls5-core、voice output sanity gate 48k/ASR、scheduled audio contract）、capability gate/smoke 91/91。HOLD 不變（非 crash-safe/power-loss-safe）。voice plugin 1.1.1 source-only、未 bundle；舊 1.0.0/1.1.0 母帶 16k label 無效（11 保留），有效母帶 b03b6f51...（10.583s PASS 9/9）。candidate e/f/g/h 與 2.1.2(i)至 2.1.7(n) 均不得發布。

- 最終候選 2.1.9-release-20261201p（ZIP SHA-256 39979ca65864d271e25c79df67ade53375559e2f5b8f4e876513d9265b461068、bytes 114437212、members 2094） 的隔離安裝 smoke 17/17（/api/about、/api/plugins 列出 npr.illustration 1.2.0、十語目錄 1475 keys、移除保留資料、無安裝根與資料目錄外寫入）。
- 十語 UI 目錄完整（1475 keys，status complete、placeholder parity、private identifier removal 皆通過）。
- 確定性核心與安全控制已在本機驗證：統一交付判定（ls5-delivery-verdict/1）、BT.709 交付色彩、持久順序不變量、階段邊界暫停／取消、鎖定產物非致命、creative card 綁定。
- dev-env 100 輪 Studio UI smoke 驗收框架已建立，最終候選的 100 輪執行仍在進行中；目前可引用的快照為 candidate c 的 35 輪部分執行（PASS 24／FAIL 11／未執行 65，FAIL 多為 harness 斷言問題，已在後續修正）。此為 dev-env，不是乾淨 Windows 驗收，也不宣稱 100/100 通過。

尚未驗證（不得視為通過）：

- 乾淨 Windows 驗收：Windows Sandbox 與標準使用者（非管理員、無預裝 Python）尚未執行；需要管理員準備環境。上述 100 輪 smoke 只在 dev-env（非乾淨 Windows）執行。
- 雲端 E2E：OpenAI 呼叫因本機儲存的 API 金鑰無效而以 HTTP 401 失敗（未產生費用）；需有效且授權的新金鑰，未驗證。
- CREATIVE／AUTONOMY：創作文本生成無可授權的生產模型來源（OpenAI 金鑰無效、Gemini 未設定、本機文字模型皆屬退役的 llama.cpp 路徑且禁入生產）；目前 BLOCKED，需使用者提供有效授權金鑰／模型來源。
- GPU 產線：ComfyUI 端到端生成、模型/LoRA 下載與續傳、休眠喚醒續接、長時排程母帶，均須實體 GPU 機器。
- 安裝路徑邊界：CJK、空白、超長路徑、非 D 槽、磁碟不足、嚴格斷網尚未驗收。
- Authenticode 簽章與 SmartScreen 行為未處理；Windows 會顯示未簽章警告。

## 授權、署名與第三方

Copyright © 2026 林宏達。原創程式碼依 GNU General Public License version 3 only（GPL-3.0-only）授權，全文見 [LICENSE](LICENSE)；權利與歷史授權見 [COPYRIGHT](COPYRIGHT) 與 [NOTICE](NOTICE)。第三方元件、上游來源與授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、[THIRD_PARTY_LICENSES.json](THIRD_PARTY_LICENSES.json) 與 [LICENSES/](LICENSES/)。發行包內附二進位元件的對應源碼與書面要約見 [SOURCE-OFFER.md](SOURCE-OFFER.md)。

v2.0.2 以前的版本曾以 MIT 授權發布；該授權不因後續 GPL-3.0-only 而撤回，原文保留於 LICENSES/LS5-through-v2.0.2-MIT.txt。

創作內容（故事、角色、劇本、配音、影片、音樂、LoRA、頻道識別）不在此授權範圍。產品與內容名稱屬其權利人；GPL 不授予商標權。

## 參與與安全

[參與指南](CONTRIBUTING.md) · [安全政策](SECURITY.md) · [貢獻紀錄](CONTRIBUTORS.md) · [署名與聯絡](ATTRIBUTION.md) · [軟體引用](CITATION.cff) · [變更紀錄](CHANGELOG.md)

## English (short)

Clapperboard (拍板) is a local-first Windows studio for short-drama production. It stores jobs, original operation IDs and delivery receipts in SQLite so the web UI, CLI and MCP can resume the same work. The backend binds loopback only.

This repository is the public source of Clapperboard 2.1.9 (source commit f11d62a), licensed GNU GPL-3.0-only, copyright © 2026 林宏達. The self-contained portable package (bundled CPython, pinned wheels, FFmpeg subset and the optional npr.illustration 1.2.0 capability plugin) is distributed as a GitHub Release asset, not inside this git tree. It is not a distribution of models, media, private story canon or channel data.

Status: REPLACED-OLD ; ZIP SHA-256 6d223f63..., 114,311,187 bytes) passed the package exclusion scan and the 17/17 isolated install smoke. Acceptance scope is a **dev-env Studio UI smoke (not clean Windows)**; clean-Windows/Sandbox acceptance is not verified. Cloud E2E is not verified (the stored OpenAI key returned HTTP 401). CREATIVE/AUTONOMY generation is blocked pending a valid authorized creative model source. GPU generation and model downloads require a physical GPU machine and are not part of this build.

Install: download the release ZIP and .sha256 from GitHub Releases, verify the hash with Get-FileHash, extract, run Install.cmd, then Start.cmd. No administrator rights, system Python or network access are required for installation.

License and attribution: see [LICENSE](LICENSE), [COPYRIGHT](COPYRIGHT), [NOTICE](NOTICE), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [SOURCE-OFFER.md](SOURCE-OFFER.md). Development history: [docs/development-archive/README.md](docs/development-archive/README.md).

## Repository layout

- 應用程式碼在 repository 根目錄（studio.py、server.py、production/、web/），對應發行包的 app tree。
- tests/：公開測試套件（略過依賴私有素材、私有產線、內部驗收工具或外部插件套件的個案，見 tests/README.md）。
- tools/i18n/：十語目錄抽取、檢查與文件檢查；tools/release/：發行工具鏈紀錄；tools/check_development_archive.py：開發紀錄驗證。
- docs/：發行與開發文件；docs/development-archive/ 是 GitHub 專用開發紀錄，不進入發行包。
- integrations/：改作自第三方的整合原始碼（保留其授權與署名）。