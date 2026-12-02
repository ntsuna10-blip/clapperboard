# 分鏡編輯器整合

這是以 [joshua1688/ComfyUI-StoryboardEditor](https://github.com/joshua1688/ComfyUI-StoryboardEditor) 的 `fbec86406b56eb88f1db47648927bd452fc951c3` 為基底的整合版本，採 [MIT 授權](LICENSE)，節點型別保留 `StoryboardEditor`。本頁不代表 ComfyUI 已安裝或整合已在目前環境驗收。

## 已有介面

節點可接收 ComfyUI 的 `IMAGE` 或影像清單，建立審片副本；前端提供匯入分鏡包、換圖、插圖、刪格及下載分鏡圖片。分鏡包沿用 `ls4-storyboard-v1` 格式，包含原圖、鏡號、來源修訂與摘要。使用副本進行審閱不等於已採納回正式作品。

主要實作為 [節點](storyboard_editor.py)、[資料包解析](review_bundle.py)與[審片儲存](review_store.py)。影像與來源資訊需通過實際匯入路徑檢查；本次文件整理沒有執行這些路徑。

## 公開來源的限制

舊文件的專用本機啟動 wrapper 不在目前公開樹，不能當成可直接執行的公開命令。[storyboard_handoff.py](../../storyboard_handoff.py) 保留資料包函式，但其命令列入口依賴未公開的專案輸入；不應以該歷史入口宣稱任意新安裝都能直接匯出。

目前環境需要相容的 ComfyUI、此節點及有效且有使用權的圖像。私人故事、角色圖片、鎖定鏡頭與審片資料庫不隨本整合提供。由使用者決定是否安裝第三方引擎，不能為了讀取這份文件而自動部署。

另見[素材保存與再利用](../../docs/development-archive/entries/05-generative-assets.md)及[導演採納](../../docs/development-archive/entries/04-director-intelligence.md)。
