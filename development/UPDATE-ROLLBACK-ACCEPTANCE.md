# UPDATE-ROLLBACK-ACCEPTANCE｜拍板 2.1.2(i) → 2.1.3(j) 更新與回退隔離驗收

- 驗收日期：2026-11-30（Asia/Taipei）
- 環境標記：**dev-env (not clean Windows)**；不代表乾淨 Windows、真實 GPU 生成、簽章或雲端 E2E 通關。
- 驗收結論：**PASS（117/117 檢查通過；4 項低嚴重度殘留，見第 5 節）**
- 本檔路徑：`<internal-docs>\UPDATE-ROLLBACK-ACCEPTANCE.md`

## 0. 結論

| 項目 | 結果 | 證據摘要 |
|---|---|---|
| 基線 v2.1.2 (i) 套件 | OK | ZIP SHA-256 `ed588124fb2c7951df5966d91765fd6239107415197a8e4749fa5d8db9f6dc55`（114,320,354 bytes） |
| 目標 v2.1.3 (j) 套件 | OK | ZIP SHA-256 `093a60776fa7f8eb0c8ff095864bb2d67d9b00b48c694fdab79f377e2d73c7eb`（114,342,316 bytes） |
| 隔離安裝 2.1.2 + Studio 啟動 + 資料標記 | **PASS**（22/22） | Install.cmd rc=0；verify 2093 檔全過；Studio 18760 回 About 2.1.2 |
| 更新到 2.1.3（`update.cmd <package-dir>`） | **PASS**（34/34） | rc=0；About 2.1.3；npr 1.2.0 + blender 0.4.0；資料標記不變；update 收據已寫；verify 過 |
| 回退到 2.1.2（`update.cmd --rollback`） | **PASS**（25/25） | rc=0；About 2.1.2；npr 1.2.0 可用（blender 0.4.0 依設計保留）；資料標記不變；verify 過 |
| 失敗安全（4 種壞套件目錄） | **PASS**（25/25） | 皆 rc=1 且 install.json byte-identical、版本/資料/收據不變、verify 過、仍可啟動 2.1.2 |
| 產品阻斷缺陷 | **0** | 更新、回退、資料與外掛保存皆通過 |
| 殘留 | 4 項低嚴重度 | R1–R4（metadata 未刷新、rollback 無收據檔），不影響資料/外掛/版本切換 |
| 正式資料 / 已發布 repo | **未觸碰** | 未寫 `%LOCALAPPDATA%`、未寫 `<data-dir>`（其最後寫入時間早於本次開始）、未發布 |

## 1. 受測套件與隔離環境

| 項目 | 值 |
|---|---|
| 基線 build | `2.1.2-release-20261201i`（product 2.1.2） |
| 目標 build | `2.1.3-release-20261201j`（product 2.1.3） |
| 基線 ZIP | `<build-root>\2.1.2-release-20261201i\clapperboard-2.1.2-release-20261201i.zip` |
| 目標 ZIP | `<build-root>\2.1.3-release-20261201j\clapperboard-2.1.3-release-20261201j.zip` |
| 解壓套件（更新 package 參數） | `<local-workspace>\release-accept-update\pkg\2.1.2\clapperboard-2.1.2-release-20261201i`、`...\pkg\2.1.3\clapperboard-2.1.3-release-20261201j` |
| 隔離安裝根 | `<local-workspace>\release-accept-update\root`（非 %LOCALAPPDATA%、非 `<data-dir>`） |
| 證據根 | `<local-workspace>\release-accept-update\evidence`（5 個 stage 目錄 + final，126+ 檔，約 160 KB） |
| 執行腳本 | `<local-workspace>\release-accept-update\_scripts\`（common.py + stage0–stage5） |
| Studio 埠 | 127.0.0.1:18760（各階段啟動前確認空閒；僅 loopback） |
| 執行環境 | Windows 10.0.26300、PowerShell 5.1、腳本以 CPython 3.14.10 執行 |
| 安裝根大小 | 2,330 檔 / 280,476,046 bytes（267.5 MiB；含 2 個 build 與 bundled runtime） |

套件完整性（解壓後以套件自帶 MANIFEST.sha256 逐檔核對）：

| 套件 | MANIFEST 檢查檔數 | missing | changed |
|---|---|---|---|
| i | 2093 | 0 | 0 |
| j | 2098 | 0 | 0 |

兩版 `runtime/manifest.json` SHA-256 同為 `ae88dc8eb711eb2900a5a7c7a8e1b80be82b88ff1e9cdf5f306aabcc24136ce4`，且 data_contract 相同（`migration=none`），符合 `update.cmd` 的 runtime-unchanged 前置條件。j 相對 i 的 payload 差異僅為：新增 `plugins/blender.npr-scene/0.4.0`（5 檔）與 `production/release.json` 版本改為 2.1.3（app 檔數 213 → 218）。

## 2. 實測流程

實際命令（皆為套件內文件記載用法）：

```text
"<pkg i>\Install.cmd" "<local-workspace>\release-accept-update\root"
"<root>\Start.cmd" --port 18760 --no-browser
"<root>\update.cmd" "<local-workspace>\release-accept-update\pkg\2.1.3\clapperboard-2.1.3-release-20261201j"
"<root>\update.cmd" --rollback
"<root>\runtime\python\python.exe" -Es -X utf8 -B "<root>\bin\clapperboard.py" verify
"<root>\runtime\python\python.exe" -Es -X utf8 -B "<root>\bin\clapperboard.py" status --json
```

### 2.1 安裝 2.1.2、啟動 Studio、寫入資料標記（PASS，22/22）

- `Install.cmd <root>` rc=0（14.24 s）；install 收據 `root\receipts\install-2.1.2-release-20261201i.json`（595 B，sha256 `8c9499e606d5d38f1601e77eea22cd938c1719bd98ed747739d74ed5fff5f56f`），內容含 `product_version=2.1.2`、`files_verified=2093`、`bundled_plugins=["npr.illustration@1.2.0"]`。
- `clapperboard.py verify`：`checked=2093, missing=[], changed=[], ok=true`（rc=0）。
- Studio 於 127.0.0.1:18760 啟動成功；`GET /api/about` 回：
  `{"name":"拍板","version":"2.1.2","author":"林宏達","license":"GPL-3.0","links":{}}`
- 資料標記（寫在 `<root>\data\acceptance-update-rollback\`）：
  - `marker.txt` SHA-256 `69809fb6e672ba60812a19b86c726864c7536e82e6f3c98acecd0f1d29b11e7f`
  - `marker.json` SHA-256 `7fb79bafb8d388ff876aefedbb6a6bcdf1e8cf8c16ff8b003a3775e7ddff2d85`
- 另以產品 API 建立可驗證的資料記錄（非僅檔案）：
  - `PUT /api/ui-settings {"language":"ja"}` → 200；之後 `GET /api/ui-settings` 回 `setting="ja"`（寫入 `<root>\data\receipts.sqlite3`）。
  - `POST /api/plugins/action {"action":"configure","id":"npr.illustration","values":{"fps":24}}` → 200；`/api/plugins` 回 `settings={"fps":24}`（寫入 `<root>\data\plugins\state.json`）。
- 停止：以 `logs/studio.json` 取得 backend pid 後 `taskkill /F`，確認埠關閉、backend 程序消失（launcher 因 backend 被強制結束回 rc=1，屬停止方式預期結果）。
- 安裝後 data 檔案數 8：marker 2、npr plugin 4、state.json、receipts.sqlite3。

### 2.2 更新到 2.1.3（PASS，34/34）

命令：`<root>\update.cmd "<j 解壓套件目錄>"`；rc=0，stdout 兩個 JSON：

```json
{"action":"update","build_id":"2.1.3-release-20261201j","files":218,"previous":"2.1.2-release-20261201i"}
{"action":"bootstrap-plugins","data_dir":"<local-workspace>\release-accept-update\root\data","plugins":[
  {"id":"blender.npr-scene","version":"0.4.0","action":"installed","sha256":null},
  {"id":"npr.illustration","version":"1.2.0","bundled":"1.2.0","action":"kept-installed"}]}
```

- 版本切換：`install.json` → `current=2.1.3-release-20261201j`、`previous=2.1.2-release-20261201i`、`versions=[i,j]`、`updated_at=2026-11-29T21:55:01+00:00`；活躍 app payload `versions/2.1.3-release-20261201j/app/production/release.json` 為 `version=2.1.3`。
- 版本回應：更新後 Studio 重新啟動，`/api/about` 回
  `{"name":"拍板","version":"2.1.3","author":"林宏達","license":"GPL-3.0","links":{}}`
- 外掛（兩者皆 enabled，見 `data/plugins/state.json` 與 `/api/plugins`）：
  - `npr.illustration 1.2.0`（沿用、未降級；設定 `fps=24` 保留；`installed_at=2026-11-29T21:54:16+00:00`）
  - `blender.npr-scene 0.4.0`（本次新裝；`installed_at=2026-11-29T21:55:01+00:00`；`compat.core_min=2.0.0`）
  - `GET /api/plugins/resolve?capability=gen.blender_animation` → `{"plugin":{"id":"blender.npr-scene","version":"0.4.0",...}}`
- 更新收據：`root\receipts\update-2.1.3-release-20261201j.json`（134 B，sha256 `f1322b7820c51712108f8fd090077bb465328f189f509389b009500d23a64e5a`）：
  `{"schema":"clapperboard-update/1","build_id":"2.1.3-release-20261201j","files":218,"at":"2026-11-29T21:55:01+00:00"}`
- `verify`：rc=0，`checked=2093, missing=[], changed=[], ok=true`。
- 資料保存：標記檔 SHA-256 前後完全相同；更新前 data 8 檔全部仍存在；data 檔案數 8 → 13（新增者皆為 blender plugin 5 檔）；`language=ja` 與 npr `fps=24` 記錄皆保留。
- Studio（j）啟動/停止乾淨（埠關閉、backend 消失）。

### 2.3 回退到 2.1.2（PASS，25/25）

命令：`<root>\update.cmd --rollback`；rc=0，stdout：

```json
{"action":"rollback","previous":"2.1.3-release-20261201j","current":"2.1.2-release-20261201i"}
{"action":"bootstrap-plugins","data_dir":"<local-workspace>\release-accept-update\root\data","plugins":[{"id":"npr.illustration","version":"1.2.0","bundled":"1.2.0","action":"kept-installed"}]}
```

- 版本切換：`install.json` → `current=2.1.2-release-20261201i`、`previous=2.1.3-release-20261201j`、`versions=[i,j]`、`updated_at=2026-11-29T21:55:10+00:00`。
- 版本回應：`/api/about` 回 `version=2.1.2`；`status --json` 亦回 `product_version=2.1.2, current=i`。
- 外掛：基線組 `npr.illustration 1.2.0` 仍 enabled（`fps=24` 保留）；`blender.npr-scene 0.4.0` 依設計保留並在 2.1.2 Studio 的 `/api/plugins` 可用（CHANGELOG 明載「rollback keeps both」，且其 `core_min=2.0.0` 與 2.1.2 相容）。
- `verify`：rc=0，`checked=2093, missing=[], changed=[], ok=true`。
- 資料保存：標記檔 SHA-256 不變；回退前 data 13 檔全部仍存在（回退後仍 13 檔）；`language=ja` 保留。
- 回退只切換 install.json pointer，未寫入 `receipts/` 檔（見 R4）。

### 2.4 失敗安全（PASS，25/25）

在目前安裝（current=i、previous=j）上以 4 種壞 `package` 參數執行 `update.cmd`：

| 案例 | package 參數 | rc | 錯誤訊息（摘要） | install.json sha256 | current | 版本目錄 | data 檔數 |
|---|---|---|---|---|---|---|---|
| 目錄不存在 | `...\fixtures\does-not-exist` | 1 | `not a Clapperboard package: ...` | 不變 | i | i,j | 13 |
| version.json 壞 JSON | `...\fixtures\corrupt-json` | 1 | `json.decoder.JSONDecodeError: Expecting property name...` | 不變 | i | i,j | 13 |
| version.json 缺 build_id | `...\fixtures\missing-build-id` | 1 | `the incoming package has no build_id` | 不變 | i | i,j | 13 |
| 缺 app payload | `...\fixtures\missing-payload` | 1 | `the incoming package payload is missing: ...` | 不變 | i | i,j | 13 |

四案例的共同驗證：`install.json` SHA-256 前後同為 `5636ad7953a02c8b2a7620110942e5552671f01ba30919b1611efa55c2b33aac`；`previous=j` 不變；`versions/` 未新增目錄；標記不變；收據清單不變；`verify` rc=0 / ok=true；重新啟動 Studio 仍回 About 2.1.2 且兩個外掛都在。

## 3. 版本／外掛／資料彙總

| 觀測點 | 安裝 2.1.2 | 更新 2.1.3 | 回退 2.1.2 |
|---|---|---|---|
| `/api/about` version | **2.1.2** | **2.1.3** | **2.1.2** |
| `install.json` current / previous | i / null | **j / i** | **i / j** |
| 活躍 app `production/release.json` | 2.1.2 | 2.1.3 | 2.1.2 |
| `install.json` product_version / build_id | 2.1.2 / i | 2.1.2 / i（R1） | 2.1.2 / i |
| `/api/plugins` 清單 | npr 1.2.0 | **npr 1.2.0 + blender 0.4.0** | **npr 1.2.0 + blender 0.4.0（保留）** |
| 資料標記 SHA-256 | `69809f…` / `7fb79b…` | 相同 | 相同 |
| data 檔案數 | 8 | 13 | 13 |
| `verify`（baseline MANIFEST） | ok, 2093 | ok, 2093 | ok, 2093 |
| `receipts/` | install-i | + update-j | 同前（rollback 無檔，R4） |

## 4. 重現方式

1. 解壓兩個 ZIP 到 `<local-workspace>\release-accept-update\pkg\{2.1.2,2.1.3}\`。
2. 依序執行 `_scripts\stage0_baseline.py`、`stage1_install_start_i.py`、`stage2_update_j.py`、`stage3_rollback_i.py`、`stage4_failure_safety.py`、`stage5_consolidate.py`（解譯器 `python`，僅 stdlib）。
3. 每階段輸出寫入 `evidence\<stage>\`；stage0 會拒絕在已安裝的根上重跑（需先清空 `root` 與 `evidence`）。

## 5. 殘留與限制

| ID | 嚴重度 | 內容 | 影響與建議 |
|---|---|---|---|
| R1 | low | 更新後 `install.json.product_version` 與 `build_id`、install-root `version.json` 未刷新，`clapperboard.py status` 仍印 product_version 2.1.2（current build 已是 j；About/UI 已是 2.1.3） | 無資料/外掛/回退影響；但 CLI status 版本字串會誤導。建議 update 時同步刷新 product_version/build_id/version.json，或在文件中明載「status 顯示安裝版本、build id 顯示目前版本」。 |
| R2 | low | 更新不置換 install-root 的 `version.json` 與 `MANIFEST.sha256`，因此更新後 `verify` 只驗證基線（i）manifest 的 2093 檔，不涵蓋 j payload | 安全性/驗收面：j payload 完整性靠 update 當下的 copy 與套件來源；本次另以解壓包 MANIFEST.sha256 驗過 j（2098 檔 0 錯）。建議後續讓 update 併入新 MANIFEST 或另存 per-build manifest。 |
| R3 | low | `install.json.bundled_plugins` 更新後仍只有 `npr.illustration@1.2.0`，未記錄 bootstrap 新裝的 blender 0.4.0（CHANGELOG 稱會記錄完整清單） | 實際 plugin state 與 `/api/plugins` 皆正確；僅 install.json 欄位陳舊。建議 update 的 bootstrap 後回寫 bundled_plugins。 |
| R4 | low | `update.cmd --rollback` 只改 install.json 並印 JSON，未在 `receipts/` 寫入 rollback 收據檔（install/update 皆會寫） | 稽核軌跡較弱；本次以 stdout + install.json + 證據 JSON 補足。建議比照 update 寫 `receipts/rollback-<build>.json`。 |

其他限制：

- 環境為 dev-env（非乾淨 Windows）；未驗 GPU 生成、Blender 實際執行（Blender 為使用者外部安裝依賴，外掛只驗安裝/列舉/能力解析，未做 render；adapter 對缺 Blender 的 fail-closed 行為屬既有設計，不在本次範圍）。
- Studio 停止採 `taskkill /F`（套件未提供 stop 子命令）；因此 launcher 回 rc=1 是停止方式的預期結果，不是產品失敗。
- 更新/回退只切換 build pointer 與 plugin bootstrap；兩版 data contract 相同（無 migration），未演練跨 schema 遷移。
- 證據收集全程未使用 ffprobe；唯一的 ffprobe 執行是 Install.ps1 內建的 bundled runtime 自檢（套件安裝行為，其版本字串已記錄於 install.json）。

## 6. 證據路徑

| 證據 | 路徑 | SHA-256 / 摘要 |
|---|---|---|
| 驗收彙總 JSON | `<local-workspace>\release-accept-update\evidence\final\acceptance-summary.json` | `08fe57c7ab5eea5c5f6345411a4345eb5daa71a331c0794c7ac79b00b835d94f` |
| 證據清單（126 檔） | `...\evidence\final\evidence-manifest.json` | `58758eb9161b9e19faabbac23dd74b8843d1316bb1aa2079da87c626085b3bd1` |
| 最終 install.json / verify / status | `...\evidence\final\install.json`、`verify.json`、`status.json` | install.json `5636ad79…` |
| 更新收據（原始檔副本） | `...\evidence\final\receipts\update-2.1.3-release-20261201j.json` | `f1322b78…` |
| 安裝收據（原始檔副本） | `...\evidence\final\receipts\install-2.1.2-release-20261201i.json` | `8c9499e6…` |
| About / 外掛 / UI 設定回應 | `...\evidence\stage2-update-j\about.json`、`plugins.json`、`ui-settings.json`；`...\stage3-rollback-i\about.json`… | 見各檔 |
| 更新 / 回退 console 與 stdout | `...\evidence\stage2-update-j\update-console.txt`、`...\stage3-rollback-i\rollback-console.txt` | 含完整 stdout/stderr |
| 資料標記與 data inventory | `...\evidence\stage1-install-start-i\marker*\`、`data-inventory.json`；stage2/stage3 同名 | 標記 SHA-256 同上 |
| 失敗安全 4 案例 | `...\evidence\stage4-failure-safety\case-*-console.txt`、`summary.json` | 含 rc 與 stderr |
| 最終安裝根（保留供覆核） | `<local-workspace>\release-accept-update\root` | current=i、previous=j、兩外掛、data 13 檔 |

## 7. 邊界聲明

- 僅寫入 `<local-workspace>\release-accept-update\`、`<internal-docs>\UPDATE-ROLLBACK-ACCEPTANCE.md` 與本次使用的解壓/證據目錄；未寫 `%LOCALAPPDATA%\Clapperboard`（不存在）、未寫 `<data-dir>`（其最後寫入時間 2026-11-29T23:48:32+08:00 早於本次開始）、未修改已發布 repo 或正式交付物。
- 隔離根（約 267 MiB）與解壓套件保留供審閱；如不需保留，可整個刪除 `<local-workspace>\release-accept-update`。
