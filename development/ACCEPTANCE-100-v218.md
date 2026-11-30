# ACCEPTANCE-100-v218｜候選 o（2.1.8 patch）100 輪 Studio UI 驗收（dev-env，非乾淨 Windows）

環境標記一律為 **dev-env (not clean Windows)**；本報告不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 通關。

本輪以 host worktree HEAD `b85c631` 的通用版本 fixture harness（另含本輪 harness 環境／相容性修正 `ac9c25b`）對目前發布候選 `2.1.8-release-20261201o` 跑完整 100 輪，並驗證 About 2.1.8、兩個內建外掛、52 項能力目錄與十語 1500 鍵。

## 0. 結論

| 項目 | 結果 |
|---|---|
| 受測候選 | `2.1.8-release-20261201o`（product **2.1.8**） |
| ZIP SHA-256 | `3467ad76e1c7df9c30db0ea413f51ec1a6b01da580c645c125aaaaa1bda6654b`（與 release-build 記錄相符） |
| About | **2.1.8**（live `GET /api/about`、J01 關於面板、H01 重啟前後一致） |
| 內建外掛 | **npr.illustration 1.2.0**＋**blender.npr-scene 0.4.0**（install.json、payload 雜湊、live `GET /api/plugins`、I01/I02 bootstrap 回報皆確認） |
| 能力目錄 | `ls5-capability-catalog-v1`，**52 項**（formal 12／optional 12／experimental 4／not_integrated 12／incompatible 2／retired 10） |
| 十語目錄 | 10 個 locale 全部 HTTP 200、各 **1500 鍵**（zh-Hant-TW/en/zh-Hans/pt-BR/ja/id/de/ru/fr/ko） |
| 100 輪結果 | **100 PASS / 0 FAIL / 0 BLOCKED** |
| 產品缺陷 | **0** |
| 剩餘未驗證 | GPU 生成、乾淨 Windows、休眠/喚醒、雲端 E2E、防毒 |
| 發行建議 | **建議發布 2.1.8 patch（dev-env 邊界內）** |

## 1. 受測候選與環境

| 項目 | 值 |
|---|---|
| 受測 build | `2.1.8-release-20261201o`（product **2.1.8**） |
| 正式 ZIP | `<local-workspace>/release-build/2.1.8-release-20261201o/clapperboard-2.1.8-release-20261201o.zip` |
| ZIP SHA-256 | `3467ad76e1c7df9c30db0ea413f51ec1a6b01da580c645c125aaaaa1bda6654b`（與 release-build 記錄相符） |
| ZIP bytes | 114,425,622 |
| 來源 commit | `b85c63198da9b771cd0d600389ef4f11b3a65462`（host worktree HEAD） |
| 內建外掛 | `npr.illustration@1.2.0`、`blender.npr-scene@0.4.0` |
| 安裝檔案 | 2104 檔（含 `MANIFEST.sha256` 與 update metadata 驗證） |
| 隔離安裝根 | `<local-workspace>/acceptance-100/v218/Clapperboard`（port 18780） |
| Lifecycle 隔離根 | `<local-workspace>/acceptance-100/v218/Clapperboard-life`（由 --install-root 衍生，I 系列用） |
| 最終結果 JSON | `<local-workspace>/acceptance-100/v218/results-100.json` |
| 最終證據目錄 | `<local-workspace>/acceptance-100/v218/evidence-final/` |
| Harness | host worktree `b85c631`＋本輪修正 `ac9c25b`（fix(acceptance): pin child PowerShell module path and seal derived update package） |
| 驅動 | Playwright + 系統 Chrome headless；每輪 worker 隔離，父行程硬上限 180s |
| 環境 | **dev-env (not clean Windows)**；未安裝到 %LOCALAPPDATA%，未寫入 `<internal-root>/data`，未重啟 port 18646 |

建置自檢（release-build 既有證據）：smoke 86/86 通過（含 capability:catalog entries=52、locales/10 keys=1500）；package scan verdict=`passed`；private marker scan 1975 檔 0 命中。

## 2. 方法與本次 harness 環境／相容性修正

### 2.1 子行程 PowerShell 5.1 的標準 PSModulePath（環境修正）

- 症狀：從帶有 PowerShell 7 模組根（例如 `<PowerShell-install>/7/Modules`、WindowsApps runtime 模組）的宿主環境啟動時，cmd 子行程的 Windows PowerShell 5.1 會停止 autoload `Microsoft.PowerShell.Utility`，`Get-FileHash` 失效；shipped `Install.cmd`／`Uninstall.cmd`／`update.cmd` 全部受影響。
- 修法（雙層）：(1) harness `run_checked()` 與 `ServerManager` 子行程環境一律使用標準 5.1 模組路徑（`%USERPROFILE%/Documents/WindowsPowerShell/Modules`、`%ProgramFiles%/WindowsPowerShell/Modules`、`%SystemRoot%/system32/WindowsPowerShell/v1.0/Modules`，與 release smoke runner 的 `_child_env` 一致）；(2) 另備 wrapper `v218/run-full.cmd` 在啟動 harness 前顯式設定同一組 PSModulePath。
- 回歸測試：子行程環境與 `run_checked` env 皆斷言標準 5.1 路徑、`ServerManager` 環境同步；本輪 `tests/test_acceptance_smoke.py` **40 tests passed**。

### 2.2 衍生第二組建需封裝 MANIFEST（updater 相容性）

- 2.1.8 lifecycle 改為 journaled updater：update 要求 incoming package 具備 `MANIFEST.sha256`，逐檔驗證 payload 雜湊（含 `version.json` 的 sha256），缺 manifest 直接拒絕。
- 舊 harness fixture（只有 version.json＋payload＋marker）在新 updater 下會失敗。修法：衍生第二組建時以 `package_payload_entries()` 重新封裝 `MANIFEST.sha256`（version.json＋全部 `versions/<build>/app/**` 檔），並保留 marker；舊版 updater 忽略 manifest 仍相容。lifecycle lineage 判斷改為接受 candidate 與衍生 build，讓 I02 直接 rollback I01 的交易，而不是重新安裝。
- 驗證：I01 update 以 journaled updater 成功（files=224，current=衍生 build、previous=candidate、資料 digest 不變）；I02 rollback rc=0 且資料不變。

### 2.3 十語鍵數 1477→1500 的處理

- 100 輪 harness 本身沒有任何 locale 鍵數硬編碼（已 grep 確認無 `1477`；B 系列是切換語言並比對可見翻譯，不驗鍵數）。repo 內唯一的 `1477` 斷言在 `tests/test_plugin_centre.py`（`>= 1477`，1500 仍成立），不屬於 100 輪 harness。
- 十語 1500 鍵以三層證據驗證：安裝後 live `GET /locales/<code>.json` 逐語 entries=1500（本報告第 3 節）、B 系列十語切換與 persistence 全 PASS、release-build smoke `locales/10` 亦為 1500。

## 3. 開跑前驗證（同 harness、獨立隔離根與 live API）

- 安裝狀態：`{"product_version":"2.1.8","build_id":"2.1.8-release-20261201o","bundled_plugins":["blender.npr-scene@0.4.0","npr.illustration@1.2.0"],"files_verified":2104}`。
- About（live）：`{"name":"拍板","version":"2.1.8","author":"林宏達","license":"GPL-3.0","links":{}}`。
- 內建外掛 payload：npr.illustration@1.2.0（`GPL-3.0-only`）、blender.npr-scene@0.4.0（`GPL-3.0-only`）；檔案雜湊與 build record 全部相符=`{"npr.illustration":true,"blender.npr-scene":true}`；live `GET /api/plugins` = `[["blender.npr-scene","0.4.0",true],["npr.illustration","1.2.0",true]]`（兩者 enabled=true）。
- 能力目錄：live `GET /capabilities.json` schema=`ls5-capability-catalog-v1`、count=52、counts=`{"experimental":4,"formal":12,"incompatible":2,"not_integrated":12,"optional":12,"retired":10}`、retired 樣本=`["gen.comfy_flux3_image","gen.comfy_fasth3_video","script.qwen35_4b_local","vision.gemma4_e4b_local","cloud.voai_tts","cloud.comfy_cloud"]`。
- 十語目錄：live `GET /locales/<code>.json` 共 10 語，全部 HTTP 200 且 entries=1500（`{"zh-Hant-TW":{"status":200,"keys":1500},"en":{"status":200,"keys":1500},"zh-Hans":{"status":200,"keys":1500},"pt-BR":{"status":200,"keys":1500},"ja":{"status":200,"keys":1500},"id":{"status":200,"keys":1500},"de":{"status":200,"keys":1500},"ru":{"status":200,"keys":1500},"fr":{"status":200,"keys":1500},"ko":{"status":200,"keys":1500}}`）。
- 開跑前 focused sanity（獨立隔離根 `<local-workspace>/acceptance-100/v218-focus/Clapperboard`、port 18781）：B01/B02/D01/D02/H01/I01/I02/I04/I05/J01/J02 = **11/11 PASS**（含 B01/B02 語言、D01/D02 plugin centre、H01/I01/I02/I04/I05 lifecycle、J01/J02 授權）。證據：`<local-workspace>/acceptance-100/v218-focus/results.json`。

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

- 全部 100 輪皆實際執行：PASS 100、FAIL 0、BLOCKED 0；父行程硬上限 180s，實測最長單輪 36.1s（I05），總耗時約 14.4 分鐘。
- 每輪 worker 退出碼：`{"0":100}`；無 watchdog 逾時、無 harness 例外、無 BLOCKED。
- 結果 JSON：`<local-workspace>/acceptance-100/v218/results-100.json`；證據：`<local-workspace>/acceptance-100/v218/evidence-final/`（每輪 id.json + 截圖）；log `<local-workspace>/acceptance-100/v218/full-run.log`。
- 伺服器日誌：tracebacks=0, database_is_locked=0, duplicate_column=0；log `<local-workspace>/acceptance-100/v218/Clapperboard/logs/studio.log`。

## 5. 關鍵輪次實際證據

- H01：重啟前後 version = `{"installed":"2.1.8","before":"2.1.8","after":"2.1.8"}`。
- J01：`GET /api/about` = `{"name":"拍板","version":"2.1.8","author":"林宏達","license":"GPL-3.0","links":{}}`（2.1.8 與關於面板一致）。
- I01（journaled update）：baseline `2.1.8-release-20261201o` → second build `2.1.8-release-20261201o-acceptance-b`；current/previous=`{"current":"2.1.8-release-20261201o-acceptance-b","previous":"2.1.8-release-20261201o"}`；資料 digest 前後相同=`true`；update bootstrap 回報含 npr.illustration=`true`、blender.npr-scene=`true`。
- I02（journaled rollback）：current 回到 `2.1.8-release-20261201o`、previous=`2.1.8-release-20261201o-acceptance-b`；rollback bootstrap 回報含 npr.illustration=`true`、blender.npr-scene=`true`；資料不動。
- I04/I05：Uninstall.cmd rc=0（data_kept=true、problems=[]、retry_needed=false）；同根重裝後 verify rc=0、checked=2104、metadata_consistent=true、data 檔案 before/after 11/11、changed=`[]`。
- J02：CSS 檔 4、selectors 318、duplicate_rule_bodies 31（<=40）、empty_rules 0。
- B01：UI 語言設定 payload supported=`["zh-Hant-TW","en","zh-Hans","pt-BR","ja","id","de","ru","fr","ko"]`（十語）；B01–B10 全 PASS。
- D01（plugin centre 空狀態）/D02（上傳 npr.illustration 1.0.0）/D03（plugin action）與 J03/J04/J05（隱私）全 PASS；F09/F10（前代 release-blocking）亦 PASS。

## 6. 產品缺陷 vs harness / 環境分類

| 來源 | 未通過輪數 | 輪次 |
|---|---|---|
| 產品 | 0 | — |
| harness | 0 | — |
| 環境 | 0 | — |

- 產品缺陷：**0**。
- 本輪在開跑前套用的 harness 環境／相容性修正（PSModulePath、衍生第二組建 MANIFEST、lineage 判斷）屬**工具修正**，不是產品缺陷，也不影響產品判定；修正後所有輪次一次通過。

## 7. 隱私 / NPR（內建外掛）檢查

- 私人標籤掃描（10 個 marker：私有標籤集合（內容不公開））：
  - 已安裝程式 payload（排除執行期 data*/logs）：**1978 個文字檔、0 命中**。
  - 候選套件 payload：**1975 個文字檔、0 命中**。
  - 全安裝樹（含執行期 data.bak-* 測試資料）另掃到 14 個命中，皆在 data.bak-*/plugins/...：來自 harness D02 上傳的測試 fixture 外掛 manifest 作者字串（非候選程式／套件 payload；候選內建外掛 manifest author 已是 `Clapperboard contributors`）。證據：`<acceptance-workdir>\v218\private-label-scan.json`。
- 候選 ZIP 建置期 marker 掃描：1975 檔 0 命中；package scan verdict=`passed`（allowlisted 27，integrity_ok=true）。
- 內建外掛授權：npr.illustration 1.2.0（GPL-3.0-only）、blender.npr-scene 0.4.0（GPL-3.0-only）；J02 授權／第三方聲明 PASS。
- 隱私輪次 J03/J04/J05 均 PASS（無非 loopback 請求、無私人資料 payload、憑證遮罩）；plugin centre 的 D 系列全 PASS。
- %LOCALAPPDATA%／正式資料：只使用 `<local-workspace>/acceptance-100/` 隔離根；候選 o 建置 smoke 的 writes_outside 為空、formal_data_before/after 相同。

## 8. 剩餘缺陷 / 未驗證（dev-env 邊界）

- 剩餘產品缺陷：**0**；剩餘 harness 缺陷：**0**（本輪 100 輪全 PASS、0 BLOCKED）。
- 未驗證（環境限制，不得宣稱通過）：
  - 乾淨 Windows／新標準使用者／Windows Sandbox（本輪為既有 dev-env 主機）。
  - 真實 GPU 生成（ComfyUI 生成、母帶輸出、artifact SHA/解碼）；生成類只驗失敗/可重試狀態。
  - 休眠／喚醒續接（sleep/wake）。
  - 雲端 E2E（OpenAI/Gemini 實際呼叫與計費）；未授權付費/外傳。
  - 防毒/Defender 實測。
- 2.1.8 的 journaled lifecycle 有 crash-recovery 設計，但本輪只以正常 update/rollback/uninstall 路徑驗證，未做真實斷電／程序終止注入；該項屬後端/發行工程驗證範圍。

## 9. 發行建議

- **建議發布 `2.1.8-release-20261201o`（patch）**，在 dev-env 範圍內：
  - 100/100 輪 PASS、0 FAIL、0 BLOCKED；全部執行且有界（最長 36.1s < 180s 硬上限）。
  - About 2.1.8 一致；兩個內建外掛與 52 項能力目錄、十語 1500 鍵皆以 live API＋輪次＋建置 smoke 三重確認。
  - journaled update/rollback 以 MANIFEST 封裝的衍生第二組建驗證通過；uninstall/reinstall 保留資料（verify 2104 檔、metadata_consistent=true）。
  - 私人標籤掃描程式／套件 payload 0 命中；授權與第三方聲明齊全。
- 條件：環境為 **dev-env（非乾淨 Windows）**；GPU 生成、休眠/喚醒、雲端 E2E、防毒與真實斷電注入未驗，發布說明不得宣稱這些已通過。

## 10. 證據與界線

- 只做驗收與報告；另修改 acceptance harness 的環境／fixture 相容性（commit `ac9c25b`）。未改 app、未改 release build、未寫入正式資料 `<internal-root>/data`、未發布、未重啟 port 18646。
- 隔離：只安裝到 `<local-workspace>/acceptance-100/`；lifecycle root 由 --install-root 衍生；未安裝到 %LOCALAPPDATA%。
- 每輪截圖／JSON：`<local-workspace>/acceptance-100/v218/evidence-final/<round>.json` 與 `<round>-*.png`（含 action/expected/checks/ui_requests/artifacts）。
- 結果 JSON schema：`acceptance-100-results/1`、env_label=`dev-env (not clean Windows)`、round_isolation=true、round_hard_timeout_s=180。
- 本報告只代表 dev-env 隔離安裝 + 空資料實例；不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 已通過。

## 11. 附錄：100 輪 PASS 清單

A01, A02, A03, A04, A05, A06, A07, A08, A09, A10, B01, B02, B03, B04, B05, B06, B07, B08, B09, B10, C01, C02, C03, C04, C05, C06, C07, C08, C09, C10, D01, D02, D03, D04, D05, D06, D07, D08, D09, D10, E01, E02, E03, E04, E05, E06, E07, E08, E09, E10, F01, F02, F03, F04, F05, F06, F07, F08, F09, F10, G01, G02, G03, G04, G05, G06, G07, G08, G09, G10, G11, G12, G13, G14, G15, H01, H02, H03, H04, H05, H06, H07, H08, H09, H10, H11, H12, H13, H14, H15, I01, I02, I03, I04, I05, J01, J02, J03, J04, J05

FAIL：（無）；BLOCKED：（無）。

