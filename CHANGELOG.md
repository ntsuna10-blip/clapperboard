# 變更紀錄 / Changelog

## 3.2.4（2026-12-07）

- Studio：改為零建置 ES Modules 單頁應用（`studio_web/`）加上 JSON API（`studio_api.py`），採嚴格 CSP；五階段製片工作台（劇本與分鏡、試拍與審閱、正式渲染、組片與混音、成片交付），保留 token／同源守衛、路徑限制、SHA-256 校驗與分段串流。
- Studio：補回 Persistent Theater（快照、搜尋、OK／STALE／MISSING 引用、已存快照差異）與 ComfyUI 工作流編輯器（目錄查詢、先預覽驗證再儲存、版本歷史）；新增工作流版本一鍵回復（HEAD 競態保護、歷史只增不減）與已存配方（完整性檢查、套用只預覽、同名不同內容拒絕）。
- Studio：AI 導演改用模板時明示降級與收據；鎖定鏡頭、過期劇場引用與無效 take 均有清楚提示與恢復；資產預覽顯示狀態並對照衍生網格的來源預覽。
- T2 影片審查：`sampled_frames` 改為八點均勻網格加上事件與可能剪點影格，影格條標籤與 T2 證據一致；`media_contract` 由 2 升為 3，既有以 2 產生的 T2 審查收據鍵因此失效，需重跑該 T2 審查（既有 pending 嘗試仍可依原請求身分續跑）。
- 修正：ComfyUI 原生像素矩形（`BOUNDING_BOX`）驗證、保留鏡頭保存物件證據、擬合審查以影像內容雜湊重用、劇場冷重播以已驗證銷售為基準、導演審查決策一律帶 `shot`。

## 3.2.3（2026-12-06）

- 導演與防返工：加入元素規格與生成閘門、劇場預覽閘門、關鍵格候選與殘差覆審、單鏡重試上限，以及失敗碼驅動的後製修復階梯（salvage ladder）與共用經驗索引。
- 精實與快取：加入選擇性重算快取與跨鏡重用、道具入口與 T1/T2 雙特質對齊、BSAI 執行期與超分證據（RelayVSR），並修正受影響測試選擇器漏選與測試環境隔離。
- 本機維護：新增 `clapperboard maintain` 本機維護工作階段與 Studio 維護面板（對接本機 Qwen4 / Strata 路徑）。
- 執行期與相容性：以 ComfyUI 0.47.0 為預設並保留 0.45.0 回退證據，Doctor、Studio 與能力索引統一共用權威依賴解析器。

## 3.2.2（2026-12-06）

- 安裝：FFmpeg 由安裝程式與 Studio 共用 clapperboard ffmpeg install，失敗會顯示原因並可在 Studio 首次引導重試。
- 安裝：Git 不再是必要元件，知識索引的 commit 證據在沒有 Git 時以檔案雜湊驗證替代。
- 安裝：Studio 首次引導會偵測 Blender，可經使用者同意後以 winget 一鍵安裝，或從官方下載頁取得。
- 解除安裝：結束時說明作品、模型與本機設定保留的位置。

## 3.2.1（已發布）

- 素材歸檔：`delivery archive` 可先預覽，再按 SHA-256 歸檔；`delivery restore` 可依日誌還原。釋放原件前會再次核對選定預覽、歸檔副本與作品引用，保留仍在使用的素材。
- 工作流索引：`visual workflow routes` 與 `select` 串接既有 resolver。新增 DA3 深度、BiRefNet 遮罩、Stable Audio SFX、逐幀 Foley 與採納參考約束的 VACE 表演。工作流單張圖像可交由作品的視覺導演覆審，並保存採納證據。
- Studio：未指定作品時開啟本機首頁，顯示作品清單或建立作品的指令。Windows 的「拍板 Studio」捷徑可直接開啟首頁。

## 3.2.0（2026-12-06）

- 資源解析：`clapperboard dependencies resolve <capability>` 依硬體、相容性、授權、品質與成本選擇候選，優先重用兩個模型根中的本機權重。加上 `--ensure` 可在授權確認後補齊缺項並驗證位元組數與 SHA-256。大型堆疊仍須 `--allow-large`，付費候選仍須作品預算授權。
- 權重來源：37 筆工作流檔案記錄固定 revision、大小及授權來源。受限下載須經上游授權。FLUX 3 可重用已識別的本機同名 VAE 異版，生成收據記錄實際使用檔案的 SHA-256。
- LTX-2.5：預設優先採用已釘選 SHA-256 的官方卷積 VAE，缺檔時用本機 diffusion VAE 的 tiled 解碼。
- 影像編輯：`shot-image --noncommercial` 可確認 Qwen-Image-2.1 Turbo 的非商用用途。
- Observed 啟動：內建 planner 驗證實際指定的 Python，其他 planner 按其指定的指令啟動。
- Wave 2 預設：自動選擇 AI 放大時優先考慮 RelayVSR 2×，Lanczos 保留為忠實基線。關鍵影格沿用已採納路徑，FLUX.2 Klein 已用本機同名 VAE 異版實跑通過，FLUX 3 保留為候選，Qwen-Image-2.1 Turbo 限非商用測試。首尾幀影片優先採 Wan 14B FLF 加獨立混音，LTX-2.5 為可選原生音畫路徑。
- 放大收據：新增牆鐘耗時與 GPU 租約量測，便於比較候選與追溯執行資源。

## 3.1.0（2026-12-06）

- 引擎與模型：Studio 新增「引擎與模型」頁，顯示 ComfyUI 狀態、本機搜尋結果、手動指定與模型缺漏；CLI 對應 `clapperboard dependencies status|use-comfyui|install-comfyui|download-model`。
- ComfyUI 搜尋：`clapperboard comfyui locate [--save]` 尋找既有安裝並寫入 `config/tools.local.json`，排除 `D:\LS5`。
- ComfyUI 一鍵安裝（選配，需同意）：以 uv 建立獨立 Python 3.12 環境，依顯示卡驅動的 CUDA 版本選擇相容 PyTorch（cu130→cu126，無 NVIDIA 時用 CPU 版），已有 ComfyUI 時不重複安裝。
- 模型下載（選配，需同意授權）：僅提供有固定來源、校驗值與授權全文的模型，下載後逐檔校驗。
- Tela `engine.tela` v0.4.11（選配）：支援 t2v、i2v、flf、ref、still，提供 H3 結構化提示與 5+17n 原生影格格點。以 anchors、head、tail、retime 對齊交付時間線與音訊，並自動搜尋本機 Qwen2 tokenizer。
- 模型容量：單一模式的必要推論權重以 64 GB 為常規門檻。大型堆疊須明確指定 `--allow-large`，並申請較大的 RAM 租約。
- GPU 仲裁：工作透過共用佇列等待有效持鎖者釋放資源。
- `h3-ncnn-vulkan` 經評估未採用，候選僅有 118.7 GiB BF16 權重，已移出現役選項。

## 3.0.1（2026-12-06）

修正版，功能凍結。

- GPU 仲裁：持鎖者身分（PID、程序名、UTC）在取得原生鎖前寫入，取得、持有、釋放各階段的忙碌回報都完整（`6ed317a`）。
- 音訊量測：響度、峰值與節拍取自同一份來源快照，量測中替換檔案不再混用兩版內容（`f90617d`）。
- 持久劇場：正式 REJECT 後不再列為 Accepted；`restore --take` 還原該 take 鎖定的 .blend（`bd9f576`）。

3.0.0 已知限制中的上述三項已解除，其餘限制不變。

## 3.0.0（2026-12-06）

Clapperboard — AI-Native Filmmaking System／拍板 — AI 原生電影製作系統。作者與維護者：林宏達。授權：GPL-3.0-only。

### 重點

- 單一執行路徑：由能力驅動的 Hybrid 流程是唯一路徑，Cinematic／Local 模式已移除，舊作品欄位無損遷移。
- 正式製片入口：`new` → `direct` → `pilot` → `render` → `assemble` → `deliver`，每步留下 SHA-256 收據；技術 QC 檢查編碼、尺寸、幀數、音訊、字幕與封面。
- 本機 AI 導演：新作品預設 Basalt Qwen4-35B，分段生成分鏡；Antigravity 為選配藝術顧問。
- 持久劇場：作品、鏡頭、物件與收據的索引，提供 search／read／resolve／snapshot／propose／commit／diff／restore。
- 確定性場景：Blender 無視窗背景執行；幾何可見度、全鏡包圍盒（含時間重映射）與主體留邊閘門以整數像素判定。
- GPU 仲裁：所有 GPU 程序經共用 guard 與 Windows Job Object 綁定程序樹；Blender probe 逾時可釋放，probe 結果依 driver／裝置／build 快取。
- 乾淨安裝：`clapperboard doctor --json` 列出缺件與修復提示。
- Studio：逐鏡審閱、採納、組片、音軌、字幕與劇場檢視。

### 已驗收成片

使用者已驗收《最後一台販賣機》與《紅燈籠》v2。成片與素材不隨軟體散布。

### 已知限制

- 僅在 Windows 11、RTX 5070（驅動 621.47）、Blender 5.3、Python 3.11–3.15 上實測；其他平台未驗證。
- 生成式步驟（ComfyUI、Wan、Klein、ACE-Step、SAM2／GroundingDINO、Basalt）需另行安裝執行環境與權重，並遵守各自授權；部分權重限非商用。
- Comfy Cloud 與 DeepSeek 介接未經付費實測（UNTESTED），預設不送件。
- GPU 忙碌時，回報的持鎖者在取得或釋放鎖的瞬間可能缺少 UTC 或引擎欄位；不影響仲裁正確性，已於 3.0.1 修正。
- 音訊量測若在量測期間被外部替換同路徑檔案，報告可能混用兩版內容；請勿在量測時改寫音檔，已於 3.0.1 修正。
- 劇場語意層在收據被正式 REJECT 後，`context understand` 可能仍顯示 Accepted；`restore --take` 在同一 plan 有多個 .blend 時可能選錯；已於 3.0.1 修正。
- 藝術品質仍需人工審閱；自動閘門通過不代表藝術採納。

### 給 v2.4.3／v2.4.4 接收者的聲明

這兩版已撤下的 ZIP 含 MIT 授權的改作材料與 GPL-3.0-only 原創程式，但封包缺少適用的 MIT 聲明與 GPL 全文。你依原授權取得的權利不受影響。GPL 全文見 [LICENSE](LICENSE)，適用的 MIT 聲明與封包雜湊見 [THIRD_PARTY_LICENSES/code.md](THIRD_PARTY_LICENSES/code.md)。2.1.x 的 FFmpeg 書面源碼要約持續至至少 2029 年 11 月。
