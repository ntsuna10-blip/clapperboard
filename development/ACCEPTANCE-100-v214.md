# ACCEPTANCE-100-v214｜候選 k（2.1.4 patch）100 輪 Studio UI 驗收（dev-env，非乾淨 Windows）

環境標記一律為 **dev-env (not clean Windows)**；本報告不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 通關。

本輪以 host worktree `ccf617a` 的通用版本 fixture harness 對目前發布候選 `2.1.4-release-20261201k` 跑完整 100 輪，並驗證 About 2.1.4 與兩個內建外掛（`npr.illustration 1.2.0`、`blender.npr-scene 0.4.0`）。

## 0. 結論

| 項目 | 結果 |
|---|---|
| 受測候選 | `2.1.4-release-20261201k`（product **2.1.4**） |
| ZIP SHA-256 | `63ff20a425324abd26b9d28f4f9a5bf02005a0b466c305025c95bea2ecfbce6d`（與 release-build 記錄相符） |
| About 版本 | **2.1.4**（live `GET /api/about` 與 J01 關於面板一致） |
| 內建外掛 | **npr.illustration 1.2.0**＋**blender.npr-scene 0.4.0**（install.json、payload 雜湊、live `GET /api/plugins`、I01/I02 bootstrap 回報皆確認） |
| 100 輪結果 | **100 PASS / 0 FAIL / 0 BLOCKED** |
| 產品缺陷 | **0** |
| 剩餘未驗證 | GPU 生成、乾淨 Windows、休眠/喚醒、雲端 E2E、防毒 |
| 發行建議 | **建議發布 2.1.4 patch（dev-env 邊界內）** |

## 1. 受測候選與環境

| 項目 | 值 |
|---|---|
| 受測 build | `2.1.4-release-20261201k`（product **2.1.4**） |
| 正式 ZIP | `<local-workspace>/release-build/2.1.4-release-20261201k/clapperboard-2.1.4-release-20261201k.zip` |
| ZIP SHA-256 | `63ff20a425324abd26b9d28f4f9a5bf02005a0b466c305025c95bea2ecfbce6d`（與 release-build 記錄相符） |
| ZIP bytes | 114,345,471 |
| 來源 commit | `ccf617a4f8814512918998a32e9d528af909a8f2`（host worktree HEAD） |
| 內建外掛 | `npr.illustration@1.2.0`、`blender.npr-scene@0.4.0`（install.json bundled_plugins） |
| 安裝檔案 | 2098 檔（`MANIFEST.sha256` 驗證通過） |
| 隔離安裝根 | `<local-workspace>/acceptance-100/v214/Clapperboard`（port 18740） |
| Lifecycle 隔離根 | `<local-workspace>/acceptance-100/v214/Clapperboard-life`（由 --install-root 衍生，I 系列用） |
| 最終結果 JSON | `<local-workspace>/acceptance-100/v214/results-100.json` |
| 最終證據目錄 | `<local-workspace>/acceptance-100/v214/evidence-final/` |
| Harness | host worktree `ccf617a`（通用版本 fixture，沿用先前修好的版本／第二組建／lifecycle teardown 修正；本輪未改 harness） |
| 驅動 | Playwright + 系統 Chrome headless；每輪 worker 隔離，父行程硬上限 180s |
| 環境 | **dev-env (not clean Windows)**；未安裝到 %LOCALAPPDATA%，未寫入 `<internal-root>/data` |

建置自檢（release-build 既有證據）：smoke 67/67 通過；package scan verdict=`passed`；private marker scan 1969 檔 0 命中。

## 2. 方法

- Harness 使用 host worktree `ccf617a` 的通用版本 fixture：`install.json`／`version.json` 導出版本、第二組建由候選 payload 衍生、lifecycle root/port 由 `--install-root`／`--port` 隔離；對 2.1.4 無需修改 harness。
- 每輪一個 worker 子行程、父行程 180s 硬上限；API 觀察只用 UI 自身 fetch（頁內 clone 讀 body），不以 Playwright Response.body()／json() 取回應。
- 以候選 k 自身 `Install.cmd` 安裝到隔離根；未安裝到 %LOCALAPPDATA%、未觸碰 `<internal-root>/data`、未重啟 port 18646。

## 3. 開跑前驗證：About 2.1.4 與兩個內建外掛

- 安裝狀態：`{"product_version":"2.1.4","build_id":"2.1.4-release-20261201k","current":"2.1.4-release-20261201k","bundled_plugins":["blender.npr-scene@0.4.0","npr.illustration@1.2.0"],"files_verified":2098}`。
- 程式 payload：npr.illustration@1.2.0、blender.npr-scene@0.4.0；manifest license `GPL-3.0-only`／`GPL-3.0-only`；payload 檔雜湊與 build record 全部相符=`{"npr.illustration":true,"blender.npr-scene":true}`。
- 安裝後 `data/plugins`：`["blender.npr-scene","npr.illustration"]`（Install.cmd 的 bundled plugin bootstrap）。
- 啟動安裝後 backend（port 18744）實際查詢：`GET /api/about` version=`2.1.4`；`GET /api/plugins` 回 `[["blender.npr-scene","0.4.0",true],["npr.illustration","1.2.0",true]]`（兩者 enabled=true）。證據：`<acceptance-workdir>\v214\bundled-plugins-probe.json`。
- 開跑前 focused sanity（同一 harness、獨立隔離根 `<local-workspace>/acceptance-100/v214-focus/Clapperboard`、port 18741）：H01/I01/I02/I04/I05/J01 = **6/6 PASS**；J01 About=`2.1.4`，I01/I02 在 2.1.4 新 update/rollback metadata 邏輯下 PASS。證據：`<local-workspace>/acceptance-100/v214-focus/results.json`。

## 4. 100 輪結果

| 類別 | 輪數 | PASS | FAIL | BLOCKED |
|---|---|---|---|---|
| install-first-launch | 10 | 10 | 0 | 0 |
| locales-settings | 10 | 10 | 0 | 0 |
| hardware-recommendation | 10 | 10 | 0 | 0 |
| plugin-lifecycle | 10 | 10 | 0 | 0 |
| model-lora-node-prompt-workflow | 10 | 10 | 0 | 0 |
| manual-production | 10 | 10 | 0 | 0 |
| autonomous-jobs | 15 | 15 | 0 | 0 |
| crash-recovery | 15 | 15 | 0 | 0 |
| update-uninstall | 5 | 5 | 0 | 0 |
| license-privacy | 5 | 5 | 0 | 0 |
| **合計** | **100** | **100** | **0** | **0** |

- 全部 100 輪皆實際執行：PASS 100、FAIL 0、BLOCKED 0；父行程硬上限 180s，實測最長單輪 34s（I05），總耗時約 14.5 分鐘。
- 每輪 worker 退出碼：`{"0":100}`；無 watchdog 逾時、無 harness 例外、無 BLOCKED。
- 結果 JSON：`<local-workspace>/acceptance-100/v214/results-100.json`；證據：`<local-workspace>/acceptance-100/v214/evidence-final/`（每輪 id.json + 截圖）；log `<local-workspace>/acceptance-100/v214/full-run.log`。
- 伺服器日誌：tracebacks=0, database_is_locked=0, duplicate_column=0；log `<local-workspace>/acceptance-100/v214/Clapperboard/logs/studio.log`。

關鍵輪次實際證據：

- H01：重啟前後 version = `{"installed":"2.1.4","before":"2.1.4","after":"2.1.4"}`。
- J01：`GET /api/about` = `{"name":"拍板","version":"2.1.4","author":"林宏達","license":"GPL-3.0","links":{}}`（版本 2.1.4 與關於面板一致）。
- I01：baseline `2.1.4-release-20261201k` → second build `2.1.4-release-20261201k-acceptance-b`；current/previous=`{"current":"2.1.4-release-20261201k-acceptance-b","previous":"2.1.4-release-20261201k"}`；資料 digest 前後相同=`true`；update bootstrap 回報含 npr.illustration=`true`、blender.npr-scene=`true`。
- I02：rollback current=`2.1.4-release-20261201k`、previous=`2.1.4-release-20261201k-acceptance-b`；rollback bootstrap 回報含 npr.illustration=`true`、blender.npr-scene=`true`；資料不動。
- I04：Uninstall.cmd rc=0（data_kept=true、retry_needed=false、problems=[]）；I05：卸載 rc=0、同根重裝後 verify rc=0、checked=2098（missing/changed 0）、data 檔案 before/after 11/11、changed=`[]`。
- J02：CSS 檔 4、selectors 307、duplicate_rule_bodies 28（<=40）、empty_rules 0。
- D01（plugin centre 空狀態）/ D02（上傳 npr.illustration 1.0.0）/ D03（plugin action demo.workflow-pack）均 PASS；F09/F10（前代 release-blocking）均 PASS。

## 5. 內建外掛與 update/rollback 專項

- 兩個內建外掛在四個獨立證據層都確認：install.json `bundled_plugins`、程式 payload 檔雜湊（與 build record 相符）、live `GET /api/plugins` enabled=true、I01 update／I02 rollback bootstrap 回報 `kept-installed`。
- 因 harness 的 A 系列每輪以 `fresh_data()` 建立空資料實例，plugin centre 的 D 輪（D01）刻意驗空狀態、D02 驗上傳；內建外掛的可見性由安裝狀態＋live API probe＋lifecycle bootstrap 輪次共同覆蓋，已列入本報告證據。
- I01/I02 在 2.1.4 新的 update/rollback metadata（version.json／MANIFEST／receipt／bundled_plugins 同步）下 PASS，second build 為候選 payload 衍生的 `2.1.4-release-20261201k-acceptance-b`（同 product_version 2.1.4）。

## 6. 產品缺陷 vs harness / 環境分類

| 來源 | 未通過輪數 | 輪次 |
|---|---|---|
| 產品 | 0 | — |
| harness | 0 | — |
| 環境 | 0 | — |

- 產品缺陷：**0**；harness 缺陷：**0**。
- 本輪未修改 app、release build 或正式資料；只做驗收與報告。

## 7. 隱私 / NPR（內建外掛）檢查

- 私人標籤掃描（10 個 marker：私有標籤集合（內容不公開））：
  - 已安裝程式 payload（排除執行期 data*/logs）：**1971 個文字檔、0 命中**。
  - 候選套件 payload：**1969 個文字檔、0 命中**。
  - 全安裝樹（含執行期 data.bak-* 測試資料）另掃到 14 個命中，皆在 data.bak-*/plugins/...：來自 harness D02 上傳的測試 fixture 外掛 manifest 作者字串（非候選程式／套件 payload；候選內建 npr.illustration 1.2.0 的 manifest author 已是 `Clapperboard contributors`）。證據：`<acceptance-workdir>\v214\private-label-scan.json`。
- 候選 ZIP 建置期 marker 掃描：1969 檔 0 命中；package scan verdict=`passed`（allowlisted 27，integrity_ok=true）。
- 內建外掛授權：npr.illustration 1.2.0（GPL-3.0-only）、blender.npr-scene 0.4.0（GPL-3.0-only）；J02 授權/第三方聲明 PASS。
- 隱私輪次 J03/J04/J05 均 PASS（無非 loopback 請求、無私人資料 payload、憑證遮罩）；plugin centre D01/D02/D03 PASS。
- %LOCALAPPDATA%／正式資料：只使用 `<local-workspace>/acceptance-100/` 隔離根；候選 k 建置 smoke 的 writes_outside 為空、formal_data_before/after 相同。

## 8. 剩餘缺陷 / 未驗證（dev-env 邊界）

- 剩餘產品缺陷：**0**；剩餘 harness 缺陷：**0**。
- 未驗證（環境限制，不得宣稱通過）：
  - 乾淨 Windows／新標準使用者／Windows Sandbox（本輪為既有 dev-env 主機）。
  - 真實 GPU 生成（ComfyUI 生成、母帶輸出、artifact SHA/解碼）；生成類只驗失敗/可重試狀態。
  - 休眠／喚醒續接（sleep/wake）。
  - 雲端 E2E（OpenAI/Gemini 實際呼叫與計費）；未授權付費/外傳。
  - 防毒/Defender 實測。

## 9. 發行建議

- **建議發布 `2.1.4-release-20261201k`（patch）**，在 dev-env 範圍內：
  - 100/100 輪 PASS、0 FAIL、0 BLOCKED；全部執行且有界（最長 34s < 180s 硬上限）。
  - About 2.1.4 一致（J01／live API／H01）；兩個內建外掛 npr.illustration 1.2.0＋blender.npr-scene 0.4.0 於 install.json、payload、live `GET /api/plugins`、I01/I02 bootstrap 回報皆確認。
  - 私人標籤掃描程式／套件 payload 0 命中；授權與第三方聲明齊全（J02 PASS）。
- 條件：環境為 **dev-env（非乾淨 Windows）**；GPU 生成、休眠/喚醒、雲端 E2E、防毒未驗，發布說明不得宣稱這些已通過。

## 10. 證據與界線

- 只做驗收與報告：未改 app、未改 release build、未寫入正式資料 `<internal-root>/data`、未發布、未重啟 port 18646。
- 隔離：只安裝到 `<local-workspace>/acceptance-100/`；lifecycle root 由 --install-root 衍生；未安裝到 %LOCALAPPDATA%。
- 每輪截圖／JSON：`<local-workspace>/acceptance-100/v214/evidence-final/<round>.json` 與 `<round>-*.png`（含 action/expected/checks/ui_requests/artifacts）。
- 結果 JSON schema：`acceptance-100-results/1`、env_label=`dev-env (not clean Windows)`、round_isolation=true、round_hard_timeout_s=180。
- 本報告只代表 dev-env 隔離安裝 + 空資料實例；不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 已通過。

## 11. 附錄：100 輪 PASS 清單

A01, A02, A03, A04, A05, A06, A07, A08, A09, A10, B01, B02, B03, B04, B05, B06, B07, B08, B09, B10, C01, C02, C03, C04, C05, C06, C07, C08, C09, C10, D01, D02, D03, D04, D05, D06, D07, D08, D09, D10, E01, E02, E03, E04, E05, E06, E07, E08, E09, E10, F01, F02, F03, F04, F05, F06, F07, F08, F09, F10, G01, G02, G03, G04, G05, G06, G07, G08, G09, G10, G11, G12, G13, G14, G15, H01, H02, H03, H04, H05, H06, H07, H08, H09, H10, H11, H12, H13, H14, H15, I01, I02, I03, I04, I05, J01, J02, J03, J04, J05

FAIL：（無）；BLOCKED：（無）。

