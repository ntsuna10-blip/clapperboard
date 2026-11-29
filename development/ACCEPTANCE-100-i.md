# ACCEPTANCE-100-i｜候選 i（2.1.2 patch）100 輪驗收與 harness 缺陷修復

環境標記一律為 **dev-env (not clean Windows)**；本報告不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 通關。

本輪目標：修掉最後 4 個 harness 版本／candidate fixture 缺陷（H01/I01/I02/J01），再以修好的 harness 對候選 i 跑完整 100 輪。
結果：聚焦 4/4 PASS；第一輪 full 100 輪為 98 PASS / 2 FAIL（I04、I05，追查為 harness lifecycle teardown 缺陷，非產品）；修復後最終 full 100 輪為 **100 PASS / 0 FAIL / 0 BLOCKED**（全部執行、全部有界）。

## 0. 結論

| 項目 | 結果 |
|---|---|
| 候選 | `2.1.2-release-20261201i`（product **2.1.2**） |
| ZIP SHA-256 | `ed588124fb2c7951df5966d91765fd6239107415197a8e4749fa5d8db9f6dc55`（與 release-build 記錄相符） |
| 聚焦 H01/I01/I02/J01 | **4/4 PASS** |
| 最終 full 100 輪 | **100 PASS / 0 FAIL / 0 BLOCKED** |
| 產品缺陷 | **0** |
| 本輪修復的 harness 缺陷 | 4 個版本/血緣 fixture（H01/I01/I02/J01）＋ 1 個 lifecycle teardown race（第一輪 I04/I05） |
| 剩餘未驗證 | GPU 生成、乾淨 Windows、休眠/喚醒、雲端 E2E、防毒 |
| 發行建議 | **建議發布 2.1.2 patch（dev-env 邊界內）** |

## 1. 受測候選與環境

| 項目 | 值 |
|---|---|
| 受測 build | `2.1.2-release-20261201i`（product **2.1.2**） |
| 正式 ZIP | `<build-root>/clapperboard-2.1.2-release-20261201i.zip` |
| ZIP SHA-256 | `ed588124fb2c7951df5966d91765fd6239107415197a8e4749fa5d8db9f6dc55`（與 release-build 記錄相符） |
| ZIP bytes | 114,320,354 |
| 來源 commit | `d5ad780ca2e8319a2f128c17b43c6950ee0cc3c5`（host worktree HEAD） |
| 內建插件 | `npr.illustration@1.2.0`（install.json bundled_plugins） |
| 隔離安裝根 | `<acceptance-workdir>/Clapperboard`（port 18702） |
| Lifecycle 隔離根 | `<acceptance-workdir>/Clapperboard-life`（由 --install-root 衍生，I 系列用） |
| 最終結果 JSON | `<acceptance-workdir>/i/results-100.json` |
| 最終證據目錄 | `<acceptance-workdir>/i/evidence-final/` |
| 第一輪（未修 teardown）結果 | `<acceptance-workdir>/i/run1-results-100.json`（98 PASS / 2 FAIL，分類見第 5 節） |
| Harness 修正 commit | `799e2a2`（test(acceptance): derive patch-build fixtures and reap lifecycle backends） |
| 驅動 | Playwright + 系統 Chrome headless；每輪 worker 隔離，父行程硬上限 180s |
| 環境 | **dev-env (not clean Windows)**；未安裝到 %LOCALAPPDATA%，未寫入 `<repo>/data` |

建置自檢（release-build 既有證據）：smoke 27/27 通過；package scan verdict=`passed`；private marker scan 1964 檔 0 命中。

## 2. Harness 缺陷與修復（本次，非產品）

### 2.1 最後 4 個版本／candidate fixture（H01/I01/I02/J01）

| 缺陷（h 全跑殘留） | 根因（寫死血緣） | 修法（本次） | 回歸輪次 |
|---|---|---|---|
| H01 後端重啟版本斷言 | 寫死 version_after == 2.1.0 | 由安裝根 install.json/version.json 讀 product_version；重啟前後都必須等於該版本 | H01 |
| J01 關於面板版本斷言 | 寫死 About 文字含 2.1.0、/api/about version 等於 2.1.0 | 由安裝根讀實際 product_version，面板文字與 API 皆比對該值 | J01 |
| I01 更新第二組建 fixture | 寫死 candidate b 路徑、current=b、previous=c | 第二組建由候選套件 payload 衍生（同 product_version、build id = candidate-acceptance-b、payload 內含 marker）；預期 current/previous 由 baseline install.json 取得 | I01 |
| I02 rollback fixture | 寫死 rollback 回 candidate c | rollback 前 baseline 由 lifecycle install.json 取得；rollback 後 current 必須等於 baseline、previous 等於 second build | I02 |

一併通用化：

- `life_root()` / `life_port()` / pkg-* / fixtures 全部由 `--install-root` 與 `--port` 衍生，candidate 之間不共用 lifecycle root（舊版固定 `acceptance-100/Clapperboard-life` 會繼承前一個候選的安裝）。
- 預設 candidate ZIP 由 `release-build/` 目錄中最新真實 build 發現（可用 `--candidate-zip` 或 `LS5_ACCEPTANCE_CANDIDATE_ZIP` 覆寫），不再寫死 2.1.0-c 路徑。
- 情境檔 H01/I01/I02/J01 的 expected 文字同步改為通用描述；harness 原始碼與情境檔已無 2.1.x／release-2026* 寫死字串。

### 2.2 全跑第一輪發現的 lifecycle teardown 缺陷（I04/I05 FAIL 的唯一根因）

- 第一輪 full（修好 4 個 fixture 後）仍見 **I04 FAIL、I05 FAIL**；I04 的 Uninstall.cmd rc=1，receipt retry_needed=true，problems：
  programs from this install root are still running (pid 19128); stop them and run Uninstall.cmd again，以及 runtime _imaging.cp314-win_amd64.pyd、logs/studio.log 被占用。
- 追查：I01 啟動 lifecycle backend 做資料種子後 `ServerManager.stop()` 只 terminate() launcher，再依 logs/studio.json 殺 backend；快速 start/stop 時 launcher 可能在寫出 studio.json 前被殺，留下孤兒 backend（實測 pid 19128 仍在 port 18704 監聽、command line 指向 Clapperboard-life\runtime\python.exe studio.py、父程序已消失、studio.json 不存在）。
- 因此 I04 面對的是真的還有 backend 在用檔案；候選 i 的 Uninstall.ps1 行為正確：拒絕移除程式檔、保留 install/Uninstall.ps1 + install.json 供重試、data 不變。I05 的失敗是 I04 未移除 install.json 的 cascade。**分類：harness，非產品缺陷。**
- 修法：ServerManager.stop() 先 taskkill /F /T launcher 程序樹（保證 backend 被收掉，即使 studio.json 未寫出），再保留 recorded-pid 清理，最後對專用 loopback port 以 netstat -ano 找出仍在監聽的 backend 並有界重試清除。
- 驗證：修復後以全新隔離根對 I01,I02,I03,I04,I05 跑 focused = **5/5 PASS**，且結束後 lifecycle port 18707 已釋放（i-fixcheck/run.log）；最終 full 100 輪 I04/I05 均 PASS。

### 2.3 回歸測試

- `tests/test_acceptance_smoke.py`：**37 tests passed**（新增 discovery、第二組建衍生、版本衍生、lifecycle teardown 等回歸）。
- `tools/acceptance_smoke.py check`：scenarios ok: 100 rounds / 94 flows / anti-slop covered=69 out-of-scope=11 total=80。
- ruff：本次未新增 finding（檔案原有 9 個既有 finding 不屬本次範圍）。

## 3. 聚焦驗收（candidate i：H01/I01/I02/J01 4/4 PASS）

隔離安裝根 `<acceptance-workdir>/i-focus-final/Clapperboard`、port 18701、空資料、候選 ZIP 明確指定；本節為最終 harness commit 799e2a2 的 focused 重跑（teardown 修復前另一次 focused 亦為 4/4，於 i-focus）。

| 輪次 | 類別 | 結果 | 實際證據 |
|---|---|---|---|
| H01 | crash-recovery | **PASS**（6 checks） | 重啟前後 /api/about version 均為 **2.1.2**（安裝版本 2.1.2） |
| I01 | update-uninstall | **PASS**（10 checks） | baseline `2.1.2-release-20261201i`；update 到 second build `2.1.2-release-20261201i-acceptance-b`；current/previous=`{"current": "2.1.2-release-20261201i-acceptance-b", "previous": "2.1.2-release-20261201i"}`；資料 digest 前後相同（3a0e0226d1d4dad6...） |
| I02 | update-uninstall | **PASS**（6 checks） | rollback rc=0；current 回到 `2.1.2-release-20261201i`、previous=`2.1.2-release-20261201i-acceptance-b`；資料 digest 不變 |
| J01 | license-privacy | **PASS**（9 checks） | 關於面板顯示 **拍板／版本 2.1.2／林宏達／GPL-3.0**；/api/about version=2.1.2 與面板一致 |

聚焦結果：`<acceptance-workdir>/i-focus-final/results-focused.json`；證據：`<acceptance-workdir>/i-focus-final/evidence-focused/`。

## 4. 最終 Full 100 輪結果（candidate i）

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

- 全部 100 輪皆實際執行：PASS 100、FAIL 0、BLOCKED 0；父行程硬上限 180s，實測最長單輪 30.4s（I05），總耗時約 14.2 分鐘。
- 每輪 worker 退出碼：`{"0": 100}`；無 watchdog 逾時、無 harness 例外、無 BLOCKED。
- 結果 JSON：`<acceptance-workdir>/i/results-100.json`；證據：`<acceptance-workdir>/i/evidence-final/`（每輪 id.json + 截圖）。
- 伺服器日誌：tracebacks=0, database_is_locked=0, duplicate_column=0；log `<acceptance-workdir>/Clapperboard/logs/studio.log`。

關鍵輪次實際證據：

- H01：重啟前後 version = `{"installed": "2.1.2", "before": "2.1.2", "after": "2.1.2"}`。
- I01：second build = `2.1.2-release-20261201i-acceptance-b`（product 2.1.2，derived from `2.1.2-release-20261201i`），current/previous = `{"current": "2.1.2-release-20261201i-acceptance-b", "previous": "2.1.2-release-20261201i"}`，資料 digest 不變。
- I02：rollback current = `2.1.2-release-20261201i`，previous = `2.1.2-release-20261201i-acceptance-b`。
- J01：/api/about = `{"name": "拍板", "version": "2.1.2", "author": "林宏達", "license": "GPL-3.0", "links": {}}`。
- J02：CSS 檔 4、selectors 307、duplicate_rule_bodies 28（<=40）、empty_rules 0。
- D01/D02（plugin lifecycle）：D01 plugins=[] 空狀態；D02 上傳 npr.illustration 1.0.0 成功並列出。
- F09/F10（前代 release-blocking）在本次 full 100 中均 PASS。

## 5. 第一輪 Full（harness 缺陷的發現與分類；非產品）

- 第一輪 full：**98 PASS / 2 FAIL / 0 BLOCKED**；FAIL 為 I04、I05，分類 **harness**（見 2.2 根因與證據）。
- 產品行為在該兩輪皆正確：Uninstall.cmd 偵測到同根 backend（pid 19128）仍執行，回 rc=1、retry_needed=true、保留 retry 狀態與資料；I05 的 Install.cmd 因 install.json 尚在而拒絕重裝（正確防護）。
- 證據：`<acceptance-workdir>/i/run1-results-100.json`、`<acceptance-workdir>/i/run1-evidence-final/I04.json`、`I05.json`、`<acceptance-workdir>/i/run1-harness-defect.json`。
- harness 修復後：I01-I05 focused 5/5 PASS（`<acceptance-workdir>/i-fixcheck/run.log`），最終 full 100 輪 100/100 PASS。

## 6. 產品缺陷 vs harness / 環境分類

| 來源 | 最終 full 未通過輪數 | 說明 |
|---|---|---|
| 產品 | 0 | 最終 100 輪 0 FAIL；第一輪 I04/I05 經追查屬 harness |
| harness | 0（最終輪） | 第一輪 I04/I05 為 harness lifecycle teardown 缺陷，已修並回歸 |
| 環境 | 0 | 本輪環境限制列於第 8 節（未執行，不冒充通過） |

- 產品缺陷：**0**。
- 本次修掉的 harness 缺陷：4 個版本/血緣 fixture（H01/I01/I02/J01）＋ 1 個 lifecycle teardown race（造成第一輪 I04/I05 FAIL）；全部有回歸測試與重跑證據。

## 7. 隱私 / NPR 檢查

- 私人標籤掃描（10 個 marker：私有標籤集合（內容不公開））：
  - 已安裝**程式 payload**（排除 runtime 使用者資料 data*/logs）：**1966 個文字檔、0 命中**。
  - 候選**套件 payload**（解開的 package 樹）：**1964 個文字檔、0 命中**。
  - 全安裝樹（含執行期 data.bak-* 測試資料）另掃到 14 個命中，全部位於 data.bak-*/plugins/npr.illustration/...：那是本 harness 於 D02 上傳的**測試 fixture 外掛**（`<acceptance-workdir>/fixtures/npr-illustration-1.0.0.zip`）manifest 作者字串 'migrated from the original internal sample picture.py'，只在隔離根的執行期測試資料，不在候選 ZIP／已安裝程式 payload；程式與套件 payload 掃描為 0 命中。
  - 證據：`<acceptance-workdir>/i/private-label-program-scan.json`（程式/套件 0 命中）、`<acceptance-workdir>/i/private-label-scan.json`（全樹，含上述測試資料命中）。
- 候選 ZIP 建置期 marker 掃描：1964 檔 0 命中；package scan final verdict=`passed`（allowlisted 27，integrity_ok=True）。
- NPR 內建插件：npr.illustration@1.2.0；manifest id=`npr.illustration`、license=`GPL-3.0-only`；payload 檔 4 個（含 adapter.py/manifest.json），plugin centre 以 D01（空狀態）/D02（上傳 npr.illustration 1.0.0）驗證 PASS；`<acceptance-workdir>/i/npr-check.json`。
- 隱私輪次：J03（無外部網路請求）、J04（無私人資料 payload）、J05（憑證不曝露）均 PASS；D01/D02 plugin centre 空狀態與上傳安裝均 PASS。
- %LOCALAPPDATA%／正式資料：本次只用 `<acceptance-workdir>/` 隔離根；候選 i 建置 smoke 的 writes_outside 為空、formal_data_before/after 相同（smoke-evidence.json）。

## 8. 剩餘缺陷 / 未驗證（dev-env 邊界）

- 剩餘產品缺陷：**0**。剩餘 harness 缺陷：**0**（本輪 100 輪全 PASS、0 BLOCKED）。
- 未驗證（環境限制，不得宣稱通過）：
  - 乾淨 Windows／新標準使用者／Windows Sandbox（本輪為既有 dev-env 主機）。
  - 真實 GPU 生成（ComfyUI 生成、母帶輸出、artifact SHA/解碼）；生成類只驗失敗/可重試狀態。
  - 休眠／喚醒續接（sleep/wake）。
  - 雲端 E2E（OpenAI/Gemini 實際呼叫與計費）；未授權付費/外傳。
  - 防毒/Defender 實測。

## 9. 發行建議

- **建議發布 2.1.2-release-20261201i（patch）**，在 dev-env 範圍內：
  - 聚焦 H01/I01/I02/J01：**4/4 PASS**（版本 2.1.2、update previous/rollback 回到 candidate、About 顯示 2.1.2）。
  - 最終 full 100 輪：**100/100 PASS、0 FAIL、0 BLOCKED**；全部輪次執行且有界（最長 30.4s < 180s 硬上限）。
  - 4 個版本/candidate fixture 與 lifecycle teardown harness 缺陷已修並有回歸測試；產品缺陷 0。
  - 私人標籤掃描 0 命中、NPR 1.2.0 內建、授權/第三方聲明齊全（J02 PASS）。
- 條件：環境為 **dev-env（非乾淨 Windows）**；GPU 生成、休眠/喚醒、雲端 E2E、防毒未驗，發布說明不得宣稱這些已通過。
- 後續建議：把 harness 修正（commit `799e2a2`）保留在 host worktree，下個 patch 直接 --candidate-zip <新 ZIP> 重跑即可，不用再改 fixture。

## 10. 證據、界線與方法

- 只改 harness／測試／報告：tools/acceptance_smoke.py、tools/acceptance_smoke_scenarios.json、tests/test_acceptance_smoke.py；未改 app、未改正式資料 <repo>/data、未改 release build、未發布、未重啟 port 18646。
- 隔離：只安裝到 `<acceptance-workdir>/`；lifecycle root 由 --install-root 衍生；未安裝到 %LOCALAPPDATA%。
- 每輪截圖／JSON：`<acceptance-workdir>/i/evidence-final/<round>.json` 與 `<round>-*.png`（含 action/expected/checks/ui_requests/artifacts）。
- 結果 JSON schema：`acceptance-100-results/1`、env_label=`dev-env (not clean Windows)`、round_isolation=True、round_hard_timeout_s=180.0。
- 本報告只代表 dev-env 隔離安裝 + 空資料實例；不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 已通過。

## 11. 附錄：100 輪 PASS 清單

A01, A02, A03, A04, A05, A06, A07, A08, A09, A10, B01, B02, B03, B04, B05, B06, B07, B08, B09, B10, C01, C02, C03, C04, C05, C06, C07, C08, C09, C10, D01, D02, D03, D04, D05, D06, D07, D08, D09, D10, E01, E02, E03, E04, E05, E06, E07, E08, E09, E10, F01, F02, F03, F04, F05, F06, F07, F08, F09, F10, G01, G02, G03, G04, G05, G06, G07, G08, G09, G10, G11, G12, G13, G14, G15, H01, H02, H03, H04, H05, H06, H07, H08, H09, H10, H11, H12, H13, H14, H15, I01, I02, I03, I04, I05, J01, J02, J03, J04, J05

FAIL：（無）；BLOCKED：（無）。
