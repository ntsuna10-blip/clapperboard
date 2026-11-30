# voice.voxcpm2-cpu 1.1.1（模型設定型插件，無新程式碼）

第二個 provider 示範：與 voice.voxcpm2 1.1.1 共用**完全相同的** `adapter.py` 與
`worker.py` 位元，唯一差異是 manifest 的 `settings` 預設（`device=cpu`、
`timesteps=8`）與身分欄位。它宣告同一個既有 capability
`voice.voxcpm2_local`，因此由既有 capability catalog／discovery 解析與排序
（鎖定 → priority → plugin id），不需要任何核心程式碼或新 capability。

本目錄只提交 manifest 與本文（可執行程式碼是複用既有插件檔，不重複入庫）。要組成可安裝
套件時，由驗收腳本把既有 `plugins-work/voice-voxcpm2-v1.1.1/adapter.py` 與
`worker.py` 以位元複本放進暫存套件（腳本會斷言 sha256 相同），安裝到隔離 registry。
可重現指令與證據位置見 `development/PLUGIN-AUTHORING-ACCEPTANCE.md`。
