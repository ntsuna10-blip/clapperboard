# LS4 分鏡編輯器

這是 `joshua1688/ComfyUI-StoryboardEditor` 的 LS4 修正版，以上游 `fbec86406b56eb88f1db47648927bd452fc951c3` 為基底，採 MIT 授權。節點類型沿用 `StoryboardEditor`。專用審片環境只載入這份修正版。

## 使用

1. 在 LS4 的「首集分鏡」展開「匯入首集素材」與「查詢並採用 Comfy 候選圖」。進入「本機圖片驗收與分鏡審片」，勾選逐鏡首圖，每鏡一張，再下載 ComfyUI 分鏡審片包。較早的首圖可填原操作 ID。
2. 在本機 ComfyUI 新增「分鏡編輯器」節點，使用「匯入 LS4 審片包」。匯入後即可換圖、插圖、刪除單格或下載分鏡 PNG。使用「開啟本機審片」可複製或輸入審片 ID。
3. ComfyUI 工作流也可將 `IMAGE` 或影像清單直接接到 `StoryboardEditor`。節點每次執行各自建立一份審片。

ZIP 保留 LS4 核對過的原 PNG、鏡號、版本雜湊與原操作 ID。ComfyUI 匯入後使用審片副本，預覽長邊上限為 2048 像素。修正版的「下載分鏡圖」會將 PNG 交給瀏覽器的下載功能。

## 本機執行

從 `repository root` 使用已安裝的 ComfyUI 0.45.0 執行環境啟動獨立審片服務。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m development.storyboard_editor_local
```

在 ComfyUI 完成啟動後開啟 `http://127.0.0.1:18717`。審片資料庫位於 `data/comfy-storyboard-review-18717/user/__ls4_storyboard/reviews.sqlite3`。在節點選「清空這份分鏡」可移除該審片的副本。流程僅使用本機 CPU，載入的工作流若含生成節點，審片包可直接匯入而不必排程執行整張圖。

此範例專案使用原本鎖定的 18 鏡 MOSS 首圖收據。可由下列指令另存一份審片包。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m storyboard_handoff --output .\data\this-time-my-turn-storyboard.zip
```
