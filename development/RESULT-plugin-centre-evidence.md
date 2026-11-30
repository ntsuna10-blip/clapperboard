# RESULT-plugin-centre-evidence｜P5 一般使用者插件中心證據面（§19）

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`
- 基線：`8430d77`（P3 plugin effects：installed/loaded/invoked/effective evidence ledger）。派工所稱 `bf747f1` 與 `8430d77` 同樹、同父 `9222e4e`、同訊息（P3 內容在本分支以 8430d77 落地；`bf747f1` 不在本分支歷史，但 tree 相同）。P1 capability catalog `ab85217`、P2 discovery `2e897ff` 已在歷史。
- 範圍：`development/PLUGIN-ECOSYSTEM-RECONCILIATION.md` §4 P5（§19 統一 Studio 插件中心使用者面）。
- 性質：唯讀延伸現役 Studio 插件中心；重用 `production/plugin_registry.py`、`production/plugin_effects.py`、`production/plugin_recommend.py`、`production/capability_catalog.py`；不新增頁面／框架／DB／推薦引擎。
- 邊界：無正式資料寫入、無 release build／publish、無新依賴；未改 delivery verdict、P3 ledger 或 P4 併行切片的檔案。

## 1. 結論

同一張插件卡片現在讓一般使用者看到：**相容性 verdict 與具體原因**（相容／已退役／不相容）、**已驗證用途**（能力清冊 status/roles＋生產與 adaptive stage 表）、**最近效果**（P3 ledger 的 effective／ineffective／unknown；提供 run 證據目錄時顯示來源與 effect）、**純資料標記**、**hybrid mode**、**更新入口**（本機可信索引有新版本時），並保留安裝／ZIP／索引／rollback／remove 原入口。插件中心另以既有 `plugin_recommend` 提供**唯讀推薦**（P1 已擋 retired/incompatible，不自動安裝），推薦顯示在既有 advanced 展開區，預設視圖維持精簡。

未知狀態不會被猜測：沒有 run 證據時效果明示「未知（尚無執行證據）」並附 API 具體原因；退役插件仍在清單中可讀，但以 badge＋原因清楚標記，不再假裝可用。

## 2. 變更

### 2.1 production/capability_catalog.py（+57 行）

- 新增純讀 `plugin_usage(capability_ids)`：以既有 `canonical_id`／`get_capability` 回每個宣告能力的 catalog status、roles、生產 stage（`STAGE_CAPABILITIES`）、adaptive stage、retired 原因、unknown 清單；只做宣告與 stage 表的對照，不宣稱執行、不寫入。stage 表就是 P2 discovery/resolution 使用的同一份單一來源。

### 2.2 production/plugin_registry.py（僅 P5 hunks：+42/−1 行）

- 新增 `compatibility_view(manifest, plugin_id, installed)`：先套 P1 退役政策（退役 plugin id 與宣告能力各給具體原因），其餘原因來自 install/update/deploy 共用的 `check_compatibility`（core range、contracts、platform、conflicts、deps）；verdict＝retired／incompatible／compatible，reasons 去重。唯讀，不執行插件碼。
- `list_plugins` additive 加 `compatibility`；installed 版本 map 由同一份 state 一次建立；歷史 keys（含 P3 `last_outcome`）不變。

### 2.3 studio.py（+54 行）

- `GET /api/plugins`：每列 additive 加 `uses`（§2.1 的 view）；既有 `effect`／`last_outcome`／`effects` summary 不變；`run_dir` 契約不變。
- 新增 `GET /api/plugins/recommend`：以既有 `plugin_recommend.recommend` 為唯一引擎；installed＝目前 enabled 列、catalog＝共用清冊、index＝既有本機可信索引；intent 預設 `mode=local, quality=standard, needs=local-production`，可用 query 收窄；回 `ls5-plugin-recommend-view/1`＋intent；retired/incompatible 已由 P1/P3 既有 gate 排除；不 install、不 enable、不寫 state。
- `POST /api/plugins/action` 新增 `update`：呼既有 `plugin_registry.update_plugin(plugin_id=..., index_path=data/plugin-index.json)`，沿用 staged update 與失敗回滾；寫入守門沿用 PLUGINS_ACTION_PATH。

### 2.4 web/plugins.js（既有模組，+231 行）

- 卡片預設視圖（精簡）：header 加相容 badge（相容／已退役／不相容，retired/incompatible 卡片左側警示條）與資料型 badge（kind≠capability-adapter 且 permissions.exec=false）；不相容／退役在下方列具體原因；效果行顯示「有效（創作卡 A/B 實測／無回退實際調用）」「A/B 未偵測到輸出改變」「最近執行：成功／失敗」「未知（尚無執行證據）」。
- 「已驗證用途」為既有卡片內收合 `details`：能力、status、roles、生產 stage、退役原因；預設收起。
- controlRow 增加「混合模式」（後端 control 早已支援 hybrid，UI 首次提供）。
- 可信索引有同 id 不同版本時顯示「更新」按鈕（呼叫 `action=update`）；安裝、拖放 ZIP、本機索引、rollback、remove 原入口不動。
- advanced 展開區（既有 `details.plugin-advanced`，非新頁面）：新增 run 證據目錄輸入（唯讀載入 P3 ledger，來源與 sha 顯示於證據行，或顯示具體 unknown 原因）與 lazy 載入的「推薦插件」清單，明示「僅提供建議，不會自動安裝」，顯示 status／reasons／warnings，不提供自動安裝。
- 十語：P3 的效果字串原本插在檔案中段，使 `extract.py` 由 1477 變 1484 而 9 語未更新（P3 遺留）；本次把所有 P3/P5 字串移到檔尾（既有 `js.plugins.001-040` 編號與順序完全不變），重新生成來源目錄，補齊九語翻譯，並讓動態文字以獨立節點呈現以利既有 DOM i18n bridge 翻譯。

### 2.5 web/studio.css（+12 行）

- 插件中心 badge（相容／退役／不相容語意色）、資料 details、推薦列、run 證據表單的緊湊樣式；預設仍以清單卡片為主。

### 2.6 web/locales/*.json（10 檔）

- `keys` 1477 → **1500**：新增 23 鍵（P3 7＋P5 16），來源 zh-Hant-TW 依 extract 順序 041–063；en／zh-Hans／pt-BR／ja／id／de／ru／fr／ko 全數翻譯，腳本感知 leak 檢查為 0。
- 既有鍵 001–040 的值與順序未變，九語既有翻譯不需重編（只做新增與重排到來源順序）。

### 2.7 tests/test_plugin_centre.py（新增，10 案）

- `plugin_usage`：roles/stages/alias/unknown/retired；`compatibility_view` 對舊 core 需求的具體原因。
- Studio API：歷史欄位＋新增 `compatibility`／`uses` 的 additive shape；無 run 證據 → unknown（含原因）、state 位元組不變；退役與不相容 installed plugin 的 badge 原因；`action=update` 走既有 staged update 並保留 previous；推薦端點只讀（不建 state）且 items/gaps/excluded 無 retired、query 收窄、非法 mode 422。
- 十語新鍵存在、順序穩定且追加在 js.plugins.040 之後；`node --check web/plugins.js` 與靜態 API／update 接線斷言。

## 3. 驗收證據（本工作樹實測）

### 3.1 乾淨基線＋只有 P5 內容（linked worktree `p5-verify-commit`，baseline 8430d77；排除同工作樹併行 P4 未提交變更）

| 集合 | 結果 |
|---|---|
| `tests/test_plugin_centre.py`（新增 10 案） | **10 passed**（5.34s） |
| 插件／i18n 回歸 20 檔（plugin registry／effects／control API／capability identity／recommend／dispatch／compat／install_tx／deploy／deps／run／stage contract／reliability／control modes／host-less plugins／engine&assistant retired／agent cli／cloud media／i18n） | **250 passed**（33.40s） |
| `tools/i18n/extract.py --check` | 1500 keys match sources |
| `tools/i18n/check.py` | parity/leak OK（9 語 leak 0） |
| `node tools/i18n/check_client.mjs` | OK（1496 pairs，4 locales） |
| `node --check web/plugins.js` | OK |
| `ruff check`（studio.py／plugin_registry.py／capability_catalog.py／test_plugin_centre.py） | All checks passed |

### 3.2 真瀏覽器 dev-env UI smoke（同乾淨內容；Playwright Chrome＋真 StudioServer＋正式 registry 唯讀複本到暫存 data dir）

- 證據：`<local-workspace>\p5-plugin-centre\smoke.json`（real run，非合成）；真截圖 `plugin-centre-zh.png`／`plugin-centre-en.png`（同目錄，未提交）。
- 14/14 checks true：9 張 installed 卡片；2 個 retired badge 且原因含「已退役」；效果 unknown 明示；npr.illustration 的已驗證用途顯示 KEYFRAMES；content.ls5-core 顯示純資料 badge；每卡 hybrid 選項；無索引時不顯示更新按鈕；推薦列有資料且不含 engine.comfyui／assistant.llama-cpp、含「不會自動安裝」；英文 context 的 DOM bridge 顯示 Retired／Effect: unknown；pageerror 0。
- 讀取正式插件 registry 僅複製到暫存目錄（唯讀來源），未寫 `<data-dir>`。

### 3.3 環境既有（非本切片）

- 主工作樹先前 4 檔 dev-env 廣域（acceptance smoke／onboarding／encyclopedia／home entry）：61 passed、2 failed；失敗皆 `test_home_entry` 在 Playwright Chrome 期待中文導覽「首頁」。同兩案（另一案 flaky 亦失敗）在 baseline 8430d77 的乾淨 linked worktree 重現（3 failed），故為瀏覽器語言／環境既有問題，不是本切片造成。
- P4 併行切片的檔案與 hunks 不在本提交，見 §4。

## 4. 提交邊界（同工作樹併行切片）

- 同一工作樹有併行切片 P4（content-pack-consumer）未提交變更：`production/plugin_registry.py` 的 L0/L1 content pack hunks、`tools/new_work_production.py`、`tools/daily_production.py`、`tests/test_content_pack_consumer.py`、`tests/test_creative_provider.py`、`development/PLUGIN_SDK.md`。
- 本提交對 `production/plugin_registry.py` 只以過濾 patch（`git apply --cached`）納入 P5 的 3 個 hunks（compatibility_view／list_plugins docstring＋installed map／compatibility 欄位），不含 P4 的 5 個 hunks；其餘檔案與 P4 完全不重疊（P4 已確認不碰 web/plugins.js、studio.py、capability_catalog.py、locales、css）。
- §3.1／3.2 在 baseline＋P5-only 的 linked worktree 重跑，確保提交內容可獨立運作。

## 5. 殘留

- 推薦的 reasons/warnings 與 catalog 退役原因仍是 server 端既有中／英資料字串，未進十語目錄（與插件 purpose／limits 同類；UI chrome 已十語）。若要全翻，需另一輪把資料字串 key 化。
- 「已驗證用途」來源是 catalog/stage 表的宣告（同一份 discovery 表），不是 run 執行歷史；執行效果仍只由 P3 ledger 提供，不會互相冒充。
- run 證據目錄需在 advanced 手動輸入或由頁面 `?run_dir=` 帶入；未自動挑最近 run（避免猜測與額外掃描）。
- 更新只從本機可信索引（同 id 不同版本）；無 GitHub／市集／簽章，符合 P5 反過度工程邊界。
- P4 的純資料 asset view／consumer 不在本提交；P5 只以 kind／permissions.exec 標記資料型。`capability_catalog` 內 `content.style-profiles` 的 limits 文案仍寫未連接，待 P4 consumer 落地後由整合者更新。
- 未做正式資料寫入、release／publish；`<local-workspace>\p5-plugin-centre`、`p5-verify-commit` 與 `.pytest-tmp` 為本機暫存證據，不進 commit。
