# 拍板 — AI 原生電影製作系統

**Clapperboard — AI-Native Filmmaking System**

## 三步快速開始

1. 執行 `Setup.exe`。安裝時可選模型資料夾，也可稍後在 Studio 設定。
2. 從開始功能表點開 **拍板 Studio**。預設瀏覽器會開啟首頁，依首頁提示沿用或安裝所需引擎與模型。
3. 在 **新作品** 輸入片名與一句話題材，按 **開始製片**。在首頁看進度，完成後可審閱、開啟交付或前往成片資料夾。

<!-- Studio 首頁截圖 -->

拍板在 Windows 本機將分鏡建成 Blender 場景，執行背景試拍並供人工審閱，支援接續渲染，最後以 FFmpeg 交付 MP4、技術 QC 與可追溯收據。作者與維護者為林宏達。[產品理念](docs/PHILOSOPHY.md)

> Clapperboard builds Blender scenes from storyboards, supports resumable rendering and human review, and delivers MP4 files with quality checks and receipts.

Studio 支援逐鏡審閱、採納、組接、音軌與字幕。導演與執行供應者可設定，作品鎖定、採納和放行由使用者決定。Basalt Qwen4 已在本機完成影像覆審。選配流程包括 Blender 控制幀、Klein 起訖圖、Wan 影片生成、3D 網格候選與 Antigravity 藝術協作。

## 目前狀態

此原始碼版本為 `3.2.1`，新增素材歸檔、工作流索引與無作品時的 Studio 首頁。`3.2.0` 已通過 Windows Sandbox 乾淨安裝、升級及反安裝驗證。使用者已驗收《最後一台販賣機》、《紅燈籠》v2 與《返航》。變更、已知限制與舊版接收者聲明見 [CHANGELOG](CHANGELOG.md)。

## 下載

目前提供已發布的 `3.2.4`。新版套件發布後可在 [Releases](https://github.com/ntsuna10-blip/clapperboard/releases) 取得。

- Windows x64 安裝包：[Clapperboard-3.2.4-Setup.exe](https://github.com/ntsuna10-blip/clapperboard/releases/download/v3.2.4/Clapperboard-3.2.4-Setup.exe)（含 Python 執行環境；安裝時可選擇下載 FFmpeg；需要 Blender 時可由 Studio 首次引導安裝）
- Python 套件與原始碼：[v3.2.4 Release](https://github.com/ntsuna10-blip/clapperboard/releases/tag/v3.2.4)・[SHA256SUMS.txt](https://github.com/ntsuna10-blip/clapperboard/releases/download/v3.2.4/SHA256SUMS.txt)

## 在 Windows 安裝

準備 Git、Python 3.11 以上、Blender（建議 5.3）與一套含 `ffmpeg.exe`、`ffprobe.exe` 的 FFmpeg。在 Git 取得的專案根目錄開啟 PowerShell，執行下列指令。範例使用 Python 3.14，請依已安裝版本調整。拍板基本套件無額外 Python 執行期依賴。

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\clapperboard.exe --version
.venv\Scripts\clapperboard.exe doctor
```

Blender 優先搜尋 PATH，然後搜尋 Windows 的標準安裝目錄。若使用可攜版，設定 `$env:CLAPPERBOARD_BLENDER = 'C:/Tools/Blender/blender.exe'`。將 FFmpeg 的 bin 路徑設定為 `$env:CLAPPERBOARD_FFMPEG_DIR = 'C:/Tools/ffmpeg/bin'`，或使用 checkout 下的 `runtime/ffmpeg/bin`。若使用動態連結版，請保留同一發行包內的 DLL。

`doctor` 的 JSON 會列出當前檢查路徑和 `repairs`。缺必要元件時退出 1。ComfyUI、Basalt 及模型權重按工作流程選配。模型依 `$env:CLAPPERBOARD_MODELS`、`config/tools.local.json`（本機覆寫，不納入版本控制）、`config/tools.json` 的 `models` 設定依序尋址，預設為 checkout 下的 `models/`。權重路徑見 `checks.models.weights`。使用 `doctor --verify-weights` 可讀取完整檔案並計算 SHA-256，有固定基準時才會標記為已驗證。

SAM2／GroundingDINO 及 ACE-Step 使用各自的選配執行環境，檔案與權重狀態分別見 `checks.observed` 和 `checks.sound`。遮罩比對與可見性量測另需在拍板的 Python 環境執行 `.venv\Scripts\python.exe -m pip install -e '.[analysis]'`。CPU 試拍只需 Blender 與 FFmpeg，使用外部 FFmpeg 時可直接從沒有 `runtime/` 的 checkout 開始。

## 第一部作品

先建立一部兩秒的短片，指令會回傳 manifest 與 storyboard 路徑。

```powershell
$cb = '.venv\Scripts\clapperboard.exe'
& $cb new first-film --local-files --premise "一座城在午夜失去影子" --duration 2 --size 320x180 --fps 24
```

新作品預設由本機 Basalt Qwen4-35B 擔任導演。安裝所需執行環境與權重後，執行 `& $cb direct first-film` 建景。可用 `director use` 切換該作品的導演，或用 `director consult first-film art_brief_answer "如何強化剪影？" --advisor antigravity` 單次詢問藝術顧問。

手動建景時，在 manifest 旁儲存有 `Camera` 相機的 `scene.blend`，將 manifest 的 `production` 設為 `{"renderer":"blender-storyboard","scene":"scene.blend"}`，再將 storyboard 設為 `{"shots":[{"id":"opening","camera":"Camera","start_frame":0,"end_frame":47}]}`。若要走 CPU 路徑，將 Blender 渲染引擎設為 Cycles，並在 manifest 頂層加入 `"render_quality":{"device":"CPU","samples":2,"denoise":false}`。

```powershell
& $cb pilot first-film --take take-001
# 確認試拍接觸表後才完整渲染
& $cb render first-film --take take-001
& $cb status first-film --take take-001
```

狀態為 `REVIEW_REQUIRED` 時，用 `review first-film --take take-001 --prepare` 取得審閱資料。人工確認通過後，依 `approve --help` 寫入決定、執行 `approve`，最後以 `deliver first-film --take take-001` 交付影片與收據。

## ComfyUI 節點工作流

以 ComfyUI 的 **API workflow JSON** 匯入工作流。Studio 的「工作流」頁提供節點操作、驗證預覽、版本、差異、恢復與配方。編輯前連接本機 ComfyUI，預設查詢 `http://127.0.0.1:8188`，可用 `CLAPPERBOARD_COMFYUI_URL` 指定其他 loopback 埠號。

```powershell
.\.venv\Scripts\python.exe -m clapperboard visual workflow catalog last-vending-machine --node-class SaveImage
.\.venv\Scripts\python.exe -m clapperboard visual workflow import last-vending-machine api-workflow.json
.\.venv\Scripts\python.exe -m clapperboard visual workflow edit last-vending-machine --base <sha256> --operations operations.json
.\.venv\Scripts\python.exe -m clapperboard visual workflow history last-vending-machine
.\.venv\Scripts\python.exe -m clapperboard visual workflow restore last-vending-machine <sha256>
```

操作檔是 JSON 陣列，每筆包含 `op` 和節點 `id`。支援 `add`、`delete`、`replace`、`set`、`unset` 和 `connect`。例如 `{"op":"set","id":"4","input":"filename_prefix","value":"opening"}`。可用 `recipe-save` 將操作存為作品配方，再以 `edit --recipe` 套用。版本和配方位於 `runs/works/<work>/workflows/`。

`visual workflow direct` 預設透過本機 Basalt 擬定操作，使用 `--provider deepseek` 時套用該作品的外部傳輸授權及預算。操作通過目標端驗證才寫入版本。編輯與儲存階段只處理工作流。

以 `visual workflow run --help` 查執行方式。每個 `LoadImage` 需以 `--input 名稱=作品來源相對路徑` 指定素材。執行綁定作品鏡頭、工作流版本、素材雜湊與本次執行 ID。影像輸出指定 `SaveImage` 節點，影片輸出使用 `--kind video` 和 `SaveVideo`。雲端新工作須指定正式鏡頭並通過單次費用硬上限檢查。本機與雲端的 `visual workflow status`、`cancel` 或 `resume` 使用相同的 `--run-id`。雲端不明提交可另帶 `--job-id` 對帳。

## 授權與致謝

現行原創程式延續 `GPL-3.0-only`（Copyright © 2026 林宏達）。撤下前的公開版接收者依原授權保有其權利。至 v2.0.2 已授出的 MIT 權利仍適用於當時涵蓋的材料。2.1.x 的 FFmpeg 書面源碼要約持續至至少 2029 年 11 月。第三方軟體、模型及素材依各自條款。Identity Edit V2 限非商用評估，Krea2 權重須按社群授權查核。歷史發行、來源碼要約與已知缺口見授權紀錄。[LICENSE](LICENSE) · [COPYRIGHT](COPYRIGHT) · [NOTICE](NOTICE) · [第三方授權](THIRD_PARTY_LICENSES/README.md)

外部程式、權重與素材依各自條款另行取得。Studio 預設使用內建樣式。若已有合法取得且符合收據雜湊的 Studio 圖像，可用 `CLAPPERBOARD_STUDIO_ART_DIR` 指定存放目錄。

上游、研究與協作者依實際角色署名。[致謝](ACKNOWLEDGEMENTS) · [貢獻者](CONTRIBUTORS) · [引用](CITATION.cff)
