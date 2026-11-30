# PLUGIN-ECOSYSTEM-RECONCILIATION｜插件生態現役對帳（唯讀）

更新：2026-11-30（Asia/Taipei）
範圍：新最高工作單「MAXIMUM CORE INTELLIGENCE & AUTONOMOUS PLUGIN ECOSYSTEM（01–26）」之 §04–§11、§17、§19、§21 插件面。
性質：唯讀對帳；不改 code／正式資料／發行／發布。唯一寫入＝本文件與 docs-only commit。
基線：<integrated-worktree> @ 92f8ae0（a5a0d62 ＋ 1 個 docs commit：工作單整合；分支 <internal-branch>，worktree clean；本稽核開始時 HEAD；其後至本文件提交前另有 docs-only commits 5464bc3、d9f6af4，程式碼狀態不變）。產品線依派工與正式清冊為 v2.1.7；樹內最新完整發行驗收文件為 2.1.4。
方法：git show/grep、唯讀 Python 匯入、pytest（只用本機暫存目錄）、<data-dir>/plugins 唯讀、真實 new-work 產片收據 <voice-workdir>-music-final\take2（HEAD 92f8ae0，ok=true）。

## 0. 結論摘要

**最大真實缺口：能力／用途層仍是分裂且硬編碼的兩套詞彙，核心只能沿固定階段表使用極少數插件；因此「可安裝 ≠ 可被發現 ≠ 被載入 ≠ 被有效使用」。**

- 路由硬編碼：production/auto_producer.py:116-119 只映射 KEYFRAMES/CLIPS 兩個 capability；tools/new_work_production.py:113-123 更把 P0 正式 new-work 路徑釘死三個 plugin id；manifest 已宣告的 alternatives 在執行期完全沒被使用（全樹只有 plugin_registry.py:498 驗證）。
- 安裝不等於生效：正式資料 <data-dir>/plugins\state.json（revision 48）有 9 個插件、6 個 enabled；P0 實際只調用 voice.voxcpm2、npr.illustration、blender.npr-scene。已啟用的 content.ls5-core（kind=skill-pack）只被列進目錄，全樹沒有任何 consumer 讀它的資料；workflow-template/model-pack/ui-pack 同樣沒有消費路徑。
- 退役元件仍被推薦：production/adaptive_deploy.py:61-79 的 local/cloud 階段表仍指向 retired 的 gen.comfy_flux3_image／gen.comfy_fasth3_video／cloud.comfy_cloud／cloud.voai_tts；production/plugin_recommendations.json 的 14 個 bundle 仍含 engine.comfyui、assistant.llama-cpp、retired capability 引用。這與工作單禁止重新引入 ComfyUI／llama.cpp／voai 直接衝突。
- 效益歸因只有創意卡 A/B：tools/new_work_production.py:1455-1516 的真實 A/B（同 timeline、有／無 creative）已在 take2 證明 KEYFRAMES／CLIPS effective=true；但沒有一般化的「已安裝→已載入→已調用→已生效→正向效益」鏈，正式 state 的 last_outcome 目前全空（record_outcome 只記最後一筆，且只在使用正式 data dir 執行時寫入）。
- 測試：插件契約 15 檔 177 collected, 176 passed, 1 failed；唯一失敗是 tests/test_plugin_combo.py 的舊 capability 映射（commit 428e20e 換掉 gen.comfy_flux3_image／gen.comfy_h3_video 後未更新測試），是真實的契約漂移訊號，不是 flaky。

矩陣統計（§2 明細）：**75 項要求＝EXISTS 14、PARTIAL 48、MISSING 13**。

## 1. 現役插件架構重建

### 1.1 版本化契約

| 元素 | 位置 | 現況 |
|---|---|---|
| 契約 schema | production/plugin_registry.py:47 ls5-plugin/1；state ls5-plugin-state/1 | 版本化，單一 schema；無遷移器 |
| 能力詞彙 | production/plugin_registry.py:52 KINDS 5 種；capabilities 為自由字串清單 | 只驗「字串清單」，不與能力清冊對照，格式無約束 |
| 必填與相容 | production/plugin_registry.py:430-561、592-685 | id/version/name/author/license/source/kind/compat/settings/permissions；requires_core、contracts、platform、conflicts、deps、requires.vram_gib 均檢查 |
| 執行型契約 | production/plugin_registry.py:472-501、production/plugin_host.py:189-202 | 僅 capability-adapter 需 entry＋stdin-json/1；resources、failure_class、resume、idempotent、alternatives、output 可宣告 |
| 契約常數 | production/plugin_registry.py:54-55 CORE_VERSION=2.0.0、CONTRACTS={plugin_api:1.0.0, capability:1.0.0, data:1.0.0} | 核心內硬編；插件可宣告相符範圍 |
| 已宣告但未使用 | alternatives：只有 plugin_registry.py:498 驗證；resume：只有 :492 驗證；failure_class：只驗證未使用；resources.cpu_s/max_mem_mb：只驗證（:485），host 只套 timeout_s（production/plugin_host.py:205）；output：plugin_registry.py:1351-1352 會驗，但現存 shipped manifest 0 個宣告 | 契約欄位多於實際能力 |
| 發布前檢查 | production/plugin_registry.py:1493-1517 | license allowlist、私人副檔名、憑證樣式；只在 CLI check-distribution（:2069-2070）被呼叫，install/deploy/upload 均未強制 |

### 1.2 生命週期、狀態與交易

| 能力 | 位置 | 現況 |
|---|---|---|
| 安裝／ZIP／路徑穿越 | production/plugin_registry.py:755-946 | 目錄或 ZIP；ZIP 可帶外部 expected_sha256；解壓上限 48 MiB/512 KiB/256 檔/壓縮比 200；拒 symlink／裝置檔／逃逸路徑 |
| 啟停／回滾／移除 | production/plugin_registry.py:950-993 | state 切換；回滾交換 previous；移除只移 state、版本檔保留 |
| 設定與使用者控制 | production/plugin_registry.py:996-1273 | schema 預設值／覆寫／effective、per-key lock、auto/hybrid/manual、priority、設定 snapshot（上限 5） |
| 部署／依賴／更新 | production/plugin_registry.py:1569-1608、1948-2008；production/plugin_deps.py:169-260 | 一個正式 deploy 入口、index 解析、依賴排序、離線 plan、快取、更新失敗回滾 |
| 交易與鎖 | production/plugin_registry.py:186-349、868-946 | <data>/plugins/.install.lock（PID＋時間、stale reclaim）、stage 目錄原子替換、state 原子寫入、update_plugin 先 staging 後切換 |
| 官方安裝器 | tools/release/source/installer/clapperboard.py:851-903 | 發行包 app/plugins/<id>/<version> bootstrap 進 <root>/data/plugins；manifest 不可讀即中止；同 id 舊版保留 kept-installed；安裝失敗讓 update 失敗；:906-950 交易式 plan＋checksum 前後對帳 |

### 1.3 隔離執行宿主

- 一請求一程序：核心不 import 插件碼；plugin_host.call 以 python -B -X utf8 <entry> 啟動，stdin 一筆 JSON、stdout 一筆 JSON（production/plugin_host.py:205-267）。
- 最小環境：只保留 PATH/SYSTEMROOT/TEMP/TMP/PYTHONIOENCODING/PYTHONUTF8（:34,50-51）；不傳憑證、DB handle。
- 邊界：stdout 上限 1 MB（超限即殺整個 process tree，:30,76-98,253-254）、stderr 只留尾部 64 KiB（:31,101-142）、timeout 預設 60s／registry 上限 1800s（production/plugin_registry.py:1313-1350）、失敗分類 5 種（timeout/nonzero_exit/protocol_error/oversized_response/spawn_error）；Windows 以 taskkill /T /F 清子樹（:54-73）。
- 不是沙箱：permissions{fs,net,exec} 只被儲存與顯示，production/plugin_host.py 無任何 permission 判斷（全 repo 無 permissions[ 執行期強制）。已出貨驗收亦記錄宿主 env 白名單會剝離 LS5_BLENDER/LS5_FFMPEG 等覆寫（development/BUNDLED-PLUGIN-ACCEPTANCE.md:206-229）。

### 1.4 派送、重試與回退

production/plugin_dispatch.py：以 select_plugin 選 capability（locked 優先、priority、id）；最多 2 次；只有 spawn_error 或（timeout 且 manifest idempotent=true）可重試，其餘直接回核心並記 last_outcome（:23-24,31-47,54-75）。正式成果只由核心提交。

### 1.5 製片路由：目前有四條實際呼叫路徑

| 路徑 | 入口 | 選擇方式 | 設定／輸出驗證 | fallback |
|---|---|---|---|---|
| A. 通用 auto-producer | production/auto_producer.py:116-119、1827-1866、2038-2172 | stage→單一 capability 硬編碼；select_plugin | request 由 _plugin_stage_request 統一；回覆先驗檔案存在／大小／sha256／覆蓋所有 shot 才複製到 clips/／keyframes/；不可用回核心一次並記 stage_plugin.fallback | 核心 ensure_keyframes/ensure_clips |
| B. P0 new-work（正式產片工具） | tools/new_work_production.py:113-123、984-1014 | 釘死 capability＋plugin id 各 3 個；require_plugins 在建立 job 前 fail-closed（:888-907）；plugins registry 以 byte-identical 複本 bootstrap（:910-951） | 同上；另要求 stage_plugin.plugin 等於預期 id、非 fallback；收據記 plugin 版本／檔案 SHA／creative SHA／A/B（:2116-2135） | **無**（_fallback_forbidden，:974-981） |
| C. 正式排程母帶 | tools/scheduled_production.py:101、1433-1477、1523-1620 | 自行 select_plugin("gen.npr_illustration")，自行讀 manifest，直接 plugin_host.call | **未經 plugin_registry.run**：不套 stored settings、不驗 manifest output schema；只驗回覆檔案／sha／shots | 無（無 NPR 即失敗） |
| D. Studio 單次執行 | studio.py:2426-2445 | 指定 plugin id | plugin_registry.run（含 settings、output schema） | 回 422／result.ok=false |

> 判讀：A/B/D 共用 plugin_registry／plugin_dispatch；C 是第四條繞過 registry.run 的呼叫路徑（見 §3 G5）。

### 1.6 能力清冊、推薦與分類

- production/capability_catalog.py：46 筆、6 狀態（formal 12／optional 8／experimental 4／not_integrated 12／retired 8／incompatible 2；:24-33）；每筆有 category、roles、scenarios、hardware、license、deps、limits、source、version、install/detect（:34-120）；validate_catalog 禁止研究項標 formal（:723-746）。
- 同一清冊被三處使用：adaptive_deploy.catalog_payload 合併 enabled 插件列（production/adaptive_deploy.py:1159-1175）、web/capabilities.json、web/encyclopedia.js。插件列由 plugin_entries 產生：id=plugin.<id>、status=optional、category=plugin、roles=manifest capabilities、hardware 全 0（production/plugin_registry.py:1276-1310）。
- 但實際路由詞彙與清冊不一致：bundle 使用的 21 個 capability 中 7 個不在 46 筆清冊內（agent.external_cli、asr.faster_whisper、assistant.local_llm、content.style-profiles、engine.comfyui、gen.blender_animation、gen.npr_illustration）；其中兩個正是 auto_producer 實際路由用的 capability。清冊另有 gen.comfy_flux3_image（retired，:160-170）、gen.comfy_fasth3_video（retired，:184-194）、voice.voxcpm2_local（formal，:197-208）、vision.gemma4_e4b_local（retired，:238-247）。
- 推薦引擎 production/plugin_recommend.py：14 個靜態 bundle（production/plugin_recommendations.json:4-61）、離線 greedy set-cover、license/source/quality/hardware 過濾（:274-318）。**但全樹沒有任何 production/Studio/onboarding caller**（只有 tests 與 release 打包引用）；且 bundle 仍引用 engine.comfyui（JSON :30,34,42,46,54）、assistant.llama-cpp／assistant.local_llm（:38-40）與 retired Comfy capability。實測 recommend({"mode":"local","quality":"standard","needs":["local-production"]}) 會回傳包含 engine.comfyui 的 items（status=unknown）。

### 1.7 Studio 插件中心與 API

- 端點：GET /api/plugins、/index、/resolve；POST /api/plugins/action（install／enable／disable／remove／rollback／install-index／control／configure）、/deploy、/upload、/run（studio.py:203-210,657-683,1047-1056,2381-2536）。loopback／Origin 寫入守門沿用既有機制。
- UI（web/plugins.js）：已安裝卡片、schema 自動設定表單（含 per-key 鎖定）、版本鎖／priority／mode（僅 auto/manual，後端支援 hybrid 但 UI 未提供，:151-173）、本機路徑／ZIP 安裝（:211-289）、本機可信索引安裝（:291-322）、共用資源分頁（:336-385）；卡片只顯示 kind／license／author／capabilities 與最後操作錯誤（:175-203），沒有相容原因、已驗證用途、實測效益、更新按鈕或推薦。
- 設定錯誤會 fail-closed 且有負向測試：未知 key／enum 外值回 422（development/BUNDLED-PLUGIN-ACCEPTANCE.md:162-168）。

### 1.8 內建插件與發行閘門

- repo 內只追蹤 5 個插件來源目錄：plugins-work/blender-npr-scene-v0.3|v0.4、voice-voxcpm2-v1.0|v1.1|v1.1.1（manifest capabilities 分別為 gen.blender_animation、voice.voxcpm2_local）。
- 發行包另外 bootstrap npr.illustration@1.2.0、blender.npr-scene@0.4.0（development/BUNDLED-PLUGIN-ACCEPTANCE.md:29,42；development/ACCEPTANCE-100-v214.md:29,49-52），並在安裝後 /api/plugins 顯示 enabled=true。
- C21–C26 是發行/整合候選（D3、rc.4、清冊偵測、教學十語、rc.5；見 <internal-root>\<internal-handoff>\HANDOVER-INDEX.md:14-23），不是插件契約本體；插件契約文件是 development/PLUGIN_SDK.md 與 registry/host 程式，C21–C26 只提供能力清冊/onboarding 與發行整合背景（已於現役樹後續切片吸收）。
- 隔離驗收有真實渲染：npr 96 幀兩次 byte-identical、Blender 96 幀兩次 byte-identical、無引擎時 fail-closed（BUNDLED-PLUGIN-ACCEPTANCE.md:71-168）；殘留：宿主 env 白名單擋掉引擎路徑覆寫、adapter 自報失敗仍回 HTTP 200（同檔 :206-233）。
- 正式 live registry（唯讀，<data-dir>/plugins\state.json revision 48）9 個插件：voice 1.1.1、npr 1.2.0、blender 0.4.0、content.ls5-core 1.0.0、agent.external-cli 0.1.0、asr.faster-whisper 1.0.0 為 enabled；assistant.llama-cpp、cloud.gemini-media、engine.comfyui 為 disabled。

### 1.9 測試與證據現況

| 測試集合 | 實測 | 備註 |
|---|---|---|
| 插件契約 15 檔（registry/host/host-caps/dispatch/run/combo/compat/deps/deploy/install-tx/control-modes/control-api/recommend/reliability/stage-contract） | **177 collected／176 passed／1 failed**（13.58s） | 失敗＝test_plugin_combo.py::test_job_completes_with_plugin_served_generation_stages；原因：測試仍用 retired 的 gen.comfy_flux3_image／gen.comfy_h3_video capability，而 auto_producer 已只認 gen.npr_illustration／gen.blender_animation（commit 428e20e），故核心 stage 執行失敗；git log 顯示測試最後一次修改 d599f3a（17:51）早於契約變更 |
| new-work／creative A/B | **33 passed**（36.36s） | 含 fail-closed、plugin bootstrap、A/B、四軌等 |
| 安裝器 lifecycle／migration（既有） | 既有收據 | tools/release/tests/test_installer_lifecycle.py、test_installer_migration.py；發行驗收另有 100 輪報告 |
| 中文／空白長路徑（本次手動） | PASS | 以 <local-workspace>\plugin-audit-tmp\中文 路徑 測試 安裝＋執行 demo adapter，回覆「你好 世界」；**repo 內無此回歸測試** |
| 真實產片 | <voice-workdir>-music-final\take2 | HEAD 92f8ae0；ok=true、254 幀 1080×1920 H.264、AAC 48 kHz、全解碼 0 錯；required 3 plugins 全 ok=true；KEYFRAMES/CLIPS creative A/B effective |

## 2. 對照新工作單 §04–§11、§17、§19、§21

判定：EXISTS＝可運作且有實證；PARTIAL＝有基礎但缺關鍵一環；MISSING＝無生效路徑；N/A＝不適用。

### 2.1 §04 強化核心共同能力（14）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 插件發現/註冊/安裝/啟停/更新/移除/回滾 | EXISTS | registry 全生命週期＋鎖＋原子交易（production/plugin_registry.py:868-1008,1569-1608,1948-2008）；安裝器 bootstrap；測試 16+ |
| 2 | 能力識別、用途發掘、版本、依賴及相容性 | PARTIAL | 版本/依賴/相容 EXISTS（:592-733,1569-1608）；**用途發掘缺**；capability 字串未對清冊驗證 |
| 3 | 知識檢索、創作理解及上下文管理 | PARTIAL | 核心有 content_index/resource_library、creative_binding；但插件知識無 consumer（content.ls5-core 只列目錄） |
| 4 | 自主選擇、能力組合及深度參數控制 | PARTIAL | 單 capability 選擇＋priority/lock（:1110-1134）、settings 注入（:1028-1054,1345-1347）；無多插件組合、無依效益選擇 |
| 5 | 型別／Schema／預設值／單位／資料驗證 | PARTIAL | manifest／settings／output schema 有（:386-561）；單位、座標、時間基準、色彩語意無共享契約 |
| 6 | 硬體辨識、GPU／RAM／磁碟／API 資源管理 | PARTIAL | adaptive_deploy.probe_hardware、install requires.vram_gib（:1520-1531）；cpu_s/max_mem_mb 未強制（:485）；無插件 GPU 調度 |
| 7 | 任務排序／租約／快取／取消／逾時／有限重試 | PARTIAL | auto_producer lease/心跳（auto_producer.py:2922-2962）、host timeout、dispatch 2 次重試；無插件輸出快取、無插件取消 API／併發上限 |
| 8 | 冪等／CAS／原子提交／持久化／異常恢復 | PARTIAL | 安裝交易/state 原子/artifact fence（auto_producer.py:733-1130）；插件執行只有 idempotent 影響重試，無副作用 CAS |
| 9 | 角色／場景／道具／攝影／動作／時間軸管理 | PARTIAL | 核心 director_bridge／creative_binding／timeline EXISTS；插件只收 per-stage creative 白名單（creative_binding.py:29-41,249-269），無資產引用契約 |
| 10 | 多模態辨識／品質評估／缺陷定位／原因診斷 | PARTIAL | 核心 review_video_qc／issue KB 有；辨識插件（ASR）enabled 但未接 QC 路徑，vision 插件缺失 |
| 11 | 局部修復／自適應校正／替代方案 | PARTIAL | 核心重試與 REGENERATE_SLOT 有；manifest alternatives 未用；無插件式修復/校正 |
| 12 | 成果驗收／採納／鎖定／版本追溯 | EXISTS | artifact lock/CAS/ls5-delivery-verdict/1（auto_producer.py:1107-1130,2601-2659）；new-work receipt 記 plugin 版本與檔案 SHA |
| 13 | 設定介面／開發模板／共用測試／診斷 | EXISTS | schema 自動表單（web/plugins.js:95-148）、scaffold（production/plugin_registry.py:1453-1490）、SDK（development/PLUGIN_SDK.md）、176 契約測試 |
| 14 | 權限／授權／安全隔離／供應鏈驗證 | PARTIAL | 權限只宣告不強制；env 白名單＋5 類失敗（host）；ZIP/index 可 pin sha256；validate_for_distribution 只 CLI；無簽章、無遠端信任根 |

### 2.2 §05 統一插件生態（3）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 所有插件共用現役版本化契約 | EXISTS | 單一 ls5-plugin/1＋registry；所有 kind 同一入口 |
| 2 | 7 類能力只用於發現、同插件可多能力 | PARTIAL | manifest 允許 capabilities 多筆 EXISTS；但無 7 類對照，清冊 category/roles 與 manifest capabilities 是兩套；install 不驗能力 id |
| 3 | 模型/LoRA/創作卡/知識/素材/Skills/工作流優先共用資源、非強制獨立插件 | PARTIAL | 共用資源索引存在（resource_library／/api/resources）；但插件型資源只有資料副本，無載入契約；model-pack 無 consumer |

### 2.3 §06 極簡插件設計 L0–L3（5）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | L0–L3 四種開發層級 | PARTIAL | 無 level 欄位；現有 kind 5 種只能近似；L0/L1 無生效路徑 |
| 2 | 優先 L0/L1，核心承擔共用工程 | MISSING | L0/L1 資料插件可安裝但不影響產片；核心只為 L2 adapter 承擔 host/dispatch |
| 3 | 復用現役 SDK／模板／Schema；僅補最小介面 | PARTIAL | PLUGIN_SDK 與 scaffold 只覆蓋 adapter；資料插件無模板、無資產 schema |
| 4 | 一般使用者可在 Studio 建立／匯入／調整純資料插件（免 Git/Python/terminal） | MISSING | 只能安裝本機路徑/ZIP；無建立資料插件、無資料 schema 表單；content.ls5-core 是外部預製包 |
| 5 | 新增相容插件不得要求修改核心 | PARTIAL | 安裝可；但要被產片使用必須改 PLUGIN_STAGE_CAPABILITIES／STAGE_PLUGINS（core edit）；資料插件則完全不生效 |

### 2.4 §07 統一契約、規格及資料結構（4）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 統一表達識別/版本/能力/條件/IO/依賴/權限/入口/恢復/品質/來源雜湊 | PARTIAL | 多數欄位已驗；IO 只有簡化 output schema（:386-427）；resume／alternatives 未用；品質/驗收條件無欄位 |
| 2 | 最小必要欄位、按需擴充；純知識/創意不強制執行入口 | EXISTS | validate_manifest 僅 adapter 要求 entry（:472-481） |
| 3 | 統一角色/場景/道具/創作意圖/分鏡/攝影/表演/語音/時間軸/媒體/成果引用 | PARTIAL | creative_binding 有 per-stage 白名單與 digest；無跨插件 ID／引用契約 |
| 4 | 輸出可作下一階段輸入；統一時間/單位/座標/色彩/影格/資產版本；無平行 Story/Shot IR | PARTIAL | stage artifact 已正規化（clips/keyframes）；時間以 frame/fps 為邊界（auto_producer.py:1869-1909）；無單位/座標/色彩契約，creative 由 adapter 各自解析 |

### 2.5 §08 吸收 harness 與成熟能力發現機制（2）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 研究 harness/Skills/MCP/Pluggy/VS Code contribution points/JSON schema 等，擇優吸收 | PARTIAL | 研究文件存在（<internal-docs>\HARNESS-REUSE-ANALYSIS.md 1-149、harness-DESKTOP-ORCHESTRATION.md）；manifest declared capabilities/settings 近似 contribution points；MCP／entry points／Skills 目錄吸收未落地 |
| 2 | 不整套搬框架；代理能力與正式製片能力分離 | EXISTS | 無 harness 框架依賴；harness 只作外部開發代理；agent.external-cli 明確 dev-only；插件宿主獨立程序 |

### 2.6 §09 核心自主發掘插件用途（5）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 不只靠作者指定階段/固定分類/名稱/人工配置 | MISSING | 兩張硬編碼 stage 表（production/auto_producer.py:116-119、tools/new_work_production.py:115-123）；production/adaptive_deploy.py:55-79 第三張 |
| 2 | 自主分析描述/文件/IO/特性/限制/互補/歷史效益/作品需求 | MISSING | 描述 i18n／manifest 只顯示；無分析器；plugin_recommend 是靜態 bundle，不是分析 |
| 3 | 能力發掘程序（發現→語意→情境→階段→組合→相容→隔離→效益→使用） | MISSING | 目前只有 select_plugin(capability)，無程序、無組合、無效益確認 |
| 4 | 同一插件在多個製片階段有效 | MISSING | stage 表一 capability 對一 plugin；無多階段註冊；new-work 釘死三個 id |
| 5 | 新用途須經相容與實測；不得為使用率強制無關插件 | PARTIAL | 沒有強制使用（正面）；但也沒有「新用途實測→採納」流程 |

### 2.7 §10 自主調度與深度控制（7）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | AI 理解/選擇；核心負責契約/權限/參數/資源/執行/狀態/採納 | PARTIAL | 核心執行/狀態/採納 EXISTS；選擇僅 capability＋priority，無 AI 候選比較 |
| 2 | 掌握何時/為何/用哪些功能/如何組合/參數/限制/有效判斷/校正 | PARTIAL | when=stage 表；參數=settings＋creative 白名單；有效判斷=artifact SHA；組合/校正無 |
| 3 | 按需發現/載入/執行/釋放；不一次注入所有文件知識 | PARTIAL | 執行是 per-call 程序、不常駐（正面）；無 on-demand 發現 API；無釋放/池化策略 |
| 4 | 相容性/權限/使用者鎖定/品質為硬條件 | PARTIAL | compatibility＋lock 為硬條件；權限未強制；品質不參與插件選擇 |
| 5 | 依品質/成功率/耗時/重工/token/資源/成本選有效方案 | MISSING | 無比較型選擇；record_outcome 只有最後一筆，無統計 |
| 6 | 保留使用者指定/優先/鎖定/自主模式 | EXISTS | control auto/hybrid/manual＋locked＋priority（:1070-1107）；UI 只有 auto/manual |
| 7 | 插件不得反向接管核心、自行提交正式成果 | EXISTS | host 只回資料；核心唯一提交；env 無憑證/DB；無核心 import |

### 2.8 §11 插件共同確定性程序（3）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 整併型別/依賴/參數/單位/正規化/雜湊/快取/資源/時間軸/媒體/錯誤/冪等/原子/釋放 | PARTIAL | registry/host/deps/artifact 有；單位換算、媒體處理、資料正規化未共享 |
| 2 | 禁止每個插件重實作共同能力 | PARTIAL | 各 adapter 自行呼叫 ffmpeg/Blender/ffprobe（plugins-work/*/adapter.py）；SDK 無共用 helper；只有 host 契約 |
| 3 | 不以自然語言取代工程操作；區分程序/配置/生成可重現性 | EXISTS | 產線以程式/FFmpeg/SQLite 執行；決定性驗收（bundled 兩次 byte-identical、voice 1.1.1）有文件；生成結果可重現性按插件聲明 |

### 2.9 §17 插件真正生效與效益歸因（5）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 完整驗證鏈 發現→用途→選擇→載入→參數→執行→成果→品質比較→採納 | PARTIAL | 真實 take2：required 3 plugins installed/selected/compat ok（receipt.plugins）、stage 執行（evidence/stages.json）、artifact SHA；缺「用途辨識」「載入狀態」「一般品質比較」 |
| 2 | 嚴格區分 installed/loaded/invoked/effective | PARTIAL | installed＝state；invoked＝stages；effective 只有 creative A/B；loaded 無獨立記錄 |
| 3 | 知識/技能/創意插件須證明對製片有可辨識作用 | PARTIAL | 創意卡 A/B 已真證（take2 KEYFRAMES/CLIPS effective；tools/new_work_production.py:1455-1516,1867-1932）；知識/技能包無效 |
| 4 | 依可比較任務評估品質/成功率/耗時/重工/token/資源/費用/維護；辨識互補/衝突/冗餘 | MISSING | 無跨任務比較、無插件間互補分析、無成功/重工統計 |
| 5 | 淘汰無效益用法，只保留有效配置 | MISSING | 無效益帳本／用途淘汰機制；last_outcome 不是效益 |

### 2.10 §19 統一 Studio 插件中心（7）

| # | 要求 | 判定 | 證據與最小缺口 |
|---|---|---|---|
| 1 | 復用現役插件中心，不建平行前端 | EXISTS | web/plugins.js＋/api/plugins*；無第二個插件 UI |
| 2 | 支援可信 GitHub/ZIP/本機/知識/Skills/創作卡/模型/LoRA/API/引擎/工作流 | PARTIAL | 本機資料夾/ZIP/本機索引 EXISTS；無 GitHub；知識/創作卡/模型/LoRA 無插件化載入 |
| 3 | 安裝/啟停/更新/移除/回滾/相容/智慧推薦 | PARTIAL | 安裝/啟停/移除/回滾 EXISTS；update_plugin 有後端但 UI 無更新；compat 有後端但 UI 不顯示原因；推薦引擎無 caller |
| 4 | 依 Schema 生成必要設定介面 | EXISTS | web/plugins.js:95-148 依 settings_schema 生成 |
| 5 | 顯示能力/已驗證用途/情境/相容性/實測效益/錯誤原因 | PARTIAL | 只顯示 capabilities 與操作錯誤；無用途/效益/相容原因（:175-203） |
| 6 | 只裝需要功能；首啟教學或跳過→推薦下載 | PARTIAL | 可停用；onboarding 推薦的是「能力下載」不是插件，未連到插件中心 |
| 7 | 一般使用者免開發環境可創作；專業風格、移除通用 AI 特徵 | PARTIAL | 內建兩插件＋設定 UI 可免開發；手動安裝仍需本機路徑，未驗一般使用者流程 |

### 2.11 §21 20 項重大缺口對帳（20）

| # | 缺口 | 判定 | 現役證據與最小缺口 |
|---|---|---|---|
| 1 | 插件宣告與實際能力不符 | PARTIAL | host/artifact 會驗檔案與 sha；但 npr settings 只存不用（BUNDLED-PLUGIN-ACCEPTANCE.md:226-229）、scheduled 路徑繞 settings（tools/scheduled_production.py:1472-1477）、four-track 寫死 blender.npr-scene 0.3.0（tools/new_work_production.py:1577,1596,1887，實際 0.4.0） |
| 2 | 核心無法發掘未預先指定用途 | MISSING | 同 §09；三張硬編碼表 |
| 3 | 插件知識已載入未影響成果 | MISSING | content.ls5-core enabled 但無 consumer（全樹只有 recommendation JSON 引用其 capability） |
| 4 | 跨插件資料語意、單位、座標不一致 | MISSING | 無單位/座標/色彩共享契約；creative 由各 adapter token 自行解讀（creative_binding.py 註解明示 adapter 詞彙） |
| 5 | 契約版本更新破壞舊插件 | PARTIAL | requires_core/contracts 有（:592-685）；428e20e 改 capability id 後舊測試/combo 破裂，無遷移與 deprecation 政策 |
| 6 | 參數未真正傳入生成後端 | PARTIAL | plugin_registry.run 有 settings 合併（:1328-1352）；npr settings store-only；scheduled 路徑未套 registry settings |
| 7 | 模型/資產更新後錯誤沿用快取 | PARTIAL | install_url 以 sha 為檔名並校驗（:1611-1640）；核心 segment cache 有；插件無輸出快取/失效契約 |
| 8 | DB 與實際產物不一致 | PARTIAL | artifact SHA/CAS/交付 verdict（auto_producer）；插件產物 materialize 前驗 sha；無插件產物與 DB 的對帳表 |
| 9 | 遠端逾時造成重複生成/扣款 | EXISTS | dispatch 只重試 spawn_error 或 idempotent timeout（:31-47）；核心 paid-call gating 另存；雲端插件目前 disabled |
| 10 | 過期租約仍可提交成果 | EXISTS | ArtifactFence CAS＋runner_token＋revision（auto_producer.py:733-1130,1786-1824）；stale runner 被拒 |
| 11 | 取消插件後殘留程序/GPU | PARTIAL | host 殺 process tree（:54-73）；windows_process_job.py 有 Job Object kill-on-close 可重用；無 GPU 配置釋放證明、無取消 API |
| 12 | 中文/空格/長路徑不相容 | EXISTS | 本次手動安裝＋執行 CJK/空白路徑 PASS；host -X utf8；無回歸測試（建議補 1 個） |
| 13 | 休眠/斷電/重啟後無法續接 | PARTIAL | registry state 原子、install lock stale reclaim、update staging 可重啟（production/plugin_registry.py:186-349）；resume 宣告未用；插件執行本身不可續接 |
| 14 | 插件文件污染核心指令 | PARTIAL | 資料包不被注入；插件 i18n/purpose 只進 UI/目錄；agent.external-cli 是 dev-only 且不進 run_pipeline；但無 plugin 文字淨化政策 |
| 15 | 插件權限過大/不安全模型載入 | PARTIAL | 權限只宣告；env 白名單；模型供應鏈 guard 另在專案層；無簽章/沙箱；BUNDLED…§8 已記錄宿主非完整沙箱 |
| 16 | 對白/影格/音訊/時間軸不一致 | PARTIAL | 核心 QC／decoder 抓 frames/audio；VoxCPM2 1.0/1.1 的 16k 標籤造成 3× 慢就是未被舊 QC 抓到的實例（voice 1.1.1 已修，plugins-work/voice-voxcpm2-v1.1.1/manifest.json）；插件契約未帶輸出取樣率/聲道宣告 |
| 17 | 品質評估錯誤拒絕合格成果 | PARTIAL | delivery verdict 有客觀檢查；無語意/藝術判斷；屬 CORE-AUTONOMY 稽核主軸 |
| 18 | 無法證明插件實際改善品質 | MISSING | 除創意卡 A/B 外無插件效益比較；§17 缺口 |
| 19 | 自適應校正與多層重試不收斂 | PARTIAL | 有界 stage retry＋失敗分類＋issue KB 斷路器；無插件層自適應/收斂政策 |
| 20 | 局部修復破壞其他已驗收成果 | PARTIAL | artifact lock/adopt/reject＋consistency gate＋downstream stale（auto_producer.py:689-930,1107-1130）；插件重跑沿用核心 fence，但無插件級局部修復契約 |

## 3. 主要真實缺口（可重現證據）

### G1 路由硬編碼，無真正用途發掘
production/auto_producer.PLUGIN_STAGE_CAPABILITIES 只有 2 個 stage；tools/new_work_production.STAGE_PLUGINS/REQUIRED_PLUGINS 把 P0 釘死 3 個 plugin id；production/adaptive_deploy.LOCAL_STAGE_CAPABILITY 是第三張表。manifest 的 alternatives 全樹無執行期使用。跨插件組合（cross-plugin composition）也沒有：同一 capability 只能選一個插件，跨插件只靠 stage 串接（npr.illustration→blender.npr-scene），沒有輸出互換/組合成新能力（composition）的規約。→ 新插件即使能力相容，也無法在不改核心的情況下被產片選中。

### G2 安裝≠生效：資料型插件完全惰性
<data-dir>/plugins\state.json 有 6 個 enabled；P0 只調用 3 個。content.ls5-core（skill-pack、permissions.exec=false）只被列進目錄；全樹搜尋 content.style-profiles 只命中 plugin_recommendations.json。workflow-template/model-pack/ui-pack 亦無 consumer（KINDS 只在 registry/recommend 出現）。→ 直接違反 §06 L0/L1 與 §25「純知識插件不改核心即可生效」。

### G3 能力詞彙分裂、retired 元件仍被推薦
- 21 個 bundle capability 有 7 個不在 46 筆清冊；兩個實際路由 capability（gen.npr_illustration、gen.blender_animation）不在清冊。
- production/adaptive_deploy.py:61-79 的 local/cloud 表使用 retired gen.comfy_flux3_image/gen.comfy_fasth3_video/cloud.comfy_cloud/cloud.voai_tts；實測 recommend("local", hardware=..., installed={}) 的 stage_plan 仍指向 retired Comfy，unmet 訊息直接寫「需要已安裝的 ComfyUI」。
- production/plugin_recommendations.json 有 engine.comfyui（5 個 bundle）、assistant.llama-cpp（local-assistant/quality-recognition-repair）、retired capability 引用；實測 recommend({needs:["local-production"]}) 回傳 engine.comfyui 為 selected item（status unknown）。
- 與新工作單「禁止重新引入 ComfyUI、llama.cpp、voai」衝突；且 plugin_recommend 目前無 caller，屬「已寫但未接、資料過時」的雙重風險。

### G4 效益歸因只有創意卡 A/B，沒有插件效益帳本
真實 take2 的 receipt.quality.creative_ab：KEYFRAMES sha256_differ=true/rgb_max_delta 4.8-7.0/effective；CLIPS 同樣 effective（tools/new_work_production.py:1455-1516）。但：
- 正式 state 的 last_outcome 全空（<data-dir>/plugins\state.json）；record_outcome 只存最後一筆（production/plugin_registry.py:352-358）。
- 沒有 installed→loaded→invoked→effective 的分欄；沒有 A/B 之外的品質/耗時/重工/token 比較；沒有插件互補/衝突/冗餘分析。

### G5 契約欄位與執行路徑不一致
- tools/scheduled_production.py:1472-1477 直接 plugin_host.call，不經 plugin_registry.run → stored settings 與 output schema 不生效；這是排程母帶路徑，風險高於一般 stage。
- tools/new_work_production.py:1577,1596,1887 寫死 blender.npr-scene 0.3.0，實際 install 為 0.4.0（take2 receipt）。
- output schema、resume、alternatives、cpu_s/max_mem_mb 已宣告但未被任一 shipped plugin/路徑使用；permissions 只宣告不強制。
- npr settings（fps/shots）只 store、adapter 以 request 為準（BUNDLED 記錄），是「宣告與實際能力不符」的具體實例。

### G6 測試漂移
插件契約 177 案唯一失敗是 test_plugin_combo：測試仍在用 gen.comfy_flux3_image／gen.comfy_h3_video，而 428e20e 已把正式路由換成 gen.npr_illustration／gen.blender_animation（測試檔最後修改 d599f3a）。這證明「契約更新未同步測試/舊插件相容政策」，不是單純測試維護問題。

### G7 一般使用者面不足
web/plugins.js 沒有：相容性原因、已驗證用途、實測效益、更新按鈕、hybrid mode、插件推薦（引擎存在但無 caller）。初學者在 onboarding 看到的是「能力下載」，與插件中心沒有連結；手動安裝仍需本機路徑。→ §19 尚未達「一般使用者可只裝需要功能並看到效果」。

## 4. Top 5 實作切片（優先序；皆 re-use 現役模組，不建第二核心）

> 對應清冊實作順序（detection/recognition → 用途發掘/效益歸因 → L0/L1）：本文件不含 detection gate（屬 development/CORE-AUTONOMY-RECONCILIATION.md）；P1 是前置，P2/P3 對應用途發掘/效益歸因，P4 對應 L0/L1，P5 為 §19 使用者面。

### P1 能力身分表收斂＋退役閘門（前置，最高優先）

- 目標：三張 stage 表收斂成 capability_catalog 的單一 stage_capabilities 資料；install/select/recommend 對 retired/incompatible capability 有明確拒因；不再有「onboarding 推薦 Comfy」。
- 檔案：production/capability_catalog.py（新增 stage→capability 表與 status_of(capability) helper；只加資料與純函式）、production/auto_producer.py（改 import 單一表）、production/adaptive_deploy.py（刪除 local/cloud 硬編碼表、改查清冊／stage 表，retired 不進 plan）、production/plugin_registry.py（validate/install/deploy 對 retired capability 回具體原因；select 排除 retired）、production/plugin_recommendations.json（移除 engine.comfyui／llama 引用，或改註記 unavailable）、production/plugin_recommend.py（過濾 retired）。
- 契約重用：ls5-capability-catalog-v1 與既有 6 狀態；不新增 schema。
- 測試/驗收：pytest 新增「retired capability 不得 install/select」「所有 stage 表的 capability 都在清冊或明確 plugin-only」「adaptive local plan 0 個 retired id」「bundle 0 個 forbidden engine」；/api/adaptive-deployment/recommend 本機 plan 不再出現 Comfy/VOAI；既有 176 插件測試＋33 new-work 測試不回歸。
- 首驗必要：**是**（否則驗收流程可能把 retired 元件拉回正式路徑）。
- 反過度工程：不建能力 ontology/服務/新 DB；不重寫 46 筆清冊；不把 gen.npr_illustration 當硬塞例外，而是照既有 entry 格式補 2 筆 plugin capability（status formal/optional、source 指向插件）。

### P2 確定性用途發掘 v1（beyond 單一硬編碼 stage）

- 目標：核心不再只問「這個 stage 的唯一 capability」，而是由「stage→role→candidate capability→enabled/compatible/priority/locked」推導有序候選，記錄 considered/skipped/why；允許同一插件多 capability；先不做語意 LLM。
- 檔案：production/plugin_registry.py（新增純讀 discover(data_dir, capability_ids=None, role=None, stage=None)，重用 select_plugin 的鎖/priority/compat；回 {id, capability, version, reasons, compatible}）、production/auto_producer.py（_plugin_stage_capability 改回傳有序候選，stage_plugin 記 considered/skipped；以 LS5_PLUGIN_DISCOVERY 預設 off 保護 P0，先開測試/隔離 run）、studio.py（GET /api/plugins/resolve 增 stage 參數或新增 read-only /api/plugins/discover）。
- 契約重用：manifest capabilities＋清冊 roles；alternatives 作為候選補充；不新增 manifest 必填欄位。
- 測試/驗收：同一 capability 兩個插件（不同 priority/lock/disabled）選擇正確；插件提供兩個 capability 可被兩個 stage 使用；unusable reply 仍 fail-closed/回退；既有 test_stage_plugin_contract 13 案＋new-work 33 案不回歸。真實 P0 驗收前以 flag off 跑一次。
- 首驗必要：**是**（§25「核心自主發掘未預先指定用途」的 v1 定義；文件需寫明此為確定性資格發掘，不是語意 LLM）。
- 反過度工程：不建 LLM reranker、不建知識圖譜、不自動下載/安裝；不把 discovery 結果寫成新 DB。

### P3 效益歸因鏈 v1（installed→loaded→invoked→effective）

- 目標：每次正式執行留下可追溯的插件效果證據：installed/selected/compat（已有）、invoked（stage 記錄）、effective（artifact 驗證＋creative A/B／替代版本 A/B）、fallback/reason；/api/plugins 顯示 last_outcome 與最近效果摘要。
- 檔案：production/plugin_dispatch.py（回傳 elapsed_s/settings_sha256/attempt/fallback；record_outcome 保持向後相容）、production/plugin_registry.py（record_outcome 只加 additive effect 欄；不新增表）、tools/new_work_production.py（plugin_evidence 增 loaded／invoked／effective；把 creative_card_ab 一般化為 stage_effect，輸出 ls5-plugin-effect/1 於 evidence/plugin-effects.json）、studio.py（/api/plugins 回 last_outcome＋effects）、web/plugins.js（顯示最後結果／有效標記）。
- 契約重用：沿用 ls5-creative-ab/1 與 receipt evidence；ls5-plugin-effect/1 只在新-work evidence，不進正式 DB。
- 測試/驗收：take2 級真實 run 的 receipt 能列出 3 個 required plugin 的 installed/loaded/invoked/effective；壞 adapter → via: core 但有 fallback_reason、不宣稱 effective；creative A/B 仍 effective；last_outcome 有值（使用正式 data dir 的執行）。
- 首驗必要：**是**（§17／§25「創作卡真正影響」與「插件實際改善」）。
- 反過度工程：不做統計模型/排行榜/跨 run 聚合服務；不新增 DB 表；不做 A/B 自動晉升。

### P4 L0/L1 宣告式資料插件生效（免程式碼）

- 目標：資料型插件（skill-pack／workflow-template／model-pack／ui-pack）有統一的「資產＋schema＋digest」載入契約，且至少一個 consumer 生效：content.style-profiles 經 creative_binding 進入 KEYFRAMES/CLIPS 請求，讓純資料插件真正影響成片。
- 檔案：production/plugin_registry.py（manifest 可選 data 區塊：assets[{path, media_type, schema?}]，驗證 path 不逃逸、檔案存在、JSON schema 子集；新增 data_assets(data_dir, capability) 純讀）、production/creative_binding.py（沒有 inputs/style_profile.json 時，向 enabled data plugin 以 select_plugin("content.style-profiles") 取資產、驗 schema、產生 style block 並記 source: plugin:<id>@<ver>＋sha256；無插件時 byte-identical）、web/plugins.js（顯示「純資料／免程式碼」與提供的能力）、development/PLUGIN_SDK.md（補資料契約；不新增 kind）。
- 契約重用：ls5-plugin/1＋既有 kind；permissions.exec=false 區分資料插件；ls5-creative-binding/1。
- 測試/驗收：資料插件 enabled → stage request 出現 creative 且 digest 不同；disabled → request byte-identical；非法資料 fail-closed；第二個同 capability 資料包以 priority 替換、核心零修改；content.ls5-core 在測試 harness 中能供應 style（不改核心）。
- 首驗必要：**是**（§06 L0/L1 與 §25 前兩項）。
- 反過度工程：不新增 level 欄位/新 kind；不建資料插件沙箱；只做一個 JSON 資產契約與一個 consumer，不一次做知識庫/LoRA/UI pack。

### P5 一般使用者插件中心證據面（§19）

- 目標：不新增前端，補齊一般使用者需要的資訊與操作：相容性原因、已驗證用途（哪些 stage 使用）、最近效果、資料型標記、hybrid mode、更新入口；推薦以唯讀方式接現役 plugin_recommend（先經 P1 過濾 retired），onboarding 推薦可連結到插件中心。
- 檔案：studio.py（/api/plugins 增量欄位：compatibility verdict、catalog status/roles、used_in stages、last_effect；新增 read-only /api/plugins/recommend 包裝 plugin_recommend.recommend）、web/plugins.js（badge／原因／hybrid select／更新按鈕／推薦區塊；移除原始 schema key 顯示問題）、production/plugin_recommend.py（若接線，加 retired 過濾與「installed 優先」顯示；不建立第二推薦引擎）。
- 契約重用：ls5-plugins/1 增量欄位（additive）、plugin_recommend 既有 schema。
- 測試/驗收：payload 測試（不相容外掛顯示原因、used_in 正確、data plugin 標記）；UI demo（沿用既有 Playwright 流程）；一般使用者可從 onboarding 走到插件中心並看到已生效/未生效；推薦不出現 retired。
- 首驗必要：**是（但可最小）**（§19 與「以正常使用者操作驗收」）。
- 反過度工程：不做市集/GitHub 下載/簽章/TUF；不做新頁面；不把 plugin_recommend 變成第二個 adaptive_deploy。

### 4.1 與 CORE-AUTONOMY 切片的去重與合流（避免兩份計畫各做一次）

同期 sibling 文件 `development/CORE-AUTONOMY-RECONCILIATION.md`（commit d9f6af4）已提出 S1–S5。兩份文件的交集必須只實作一次：

| 本文件 | CORE-AUTONOMY | 合流規則 |
|---|---|---|
| P1 能力身分表收斂＋退役閘門 | S3 第 1-2 點（catalog↔manifest 身分統一、stage 由 capability 解析） | 合併為單一實作；本文件提供 manifest/stage 表與退役 gate 的細節，S3 提供 installed_report 與 selection 的插入點 |
| P2 確定性用途發掘 v1 | S3 第 2 點（只要求 capability、不再要求 plugin id） | 合併；discovery 的 considered/skipped 與 flag 由本文件補，驗收條件取兩者交集 |
| P3 效益歸因鏈 | S3 第 3 點（plugin_use 四態）＋S4（版本感知 artifact、品質證據歸因） | 合併；plugin 側 last_outcome/effect API 由本文件補，stale/lock 語意由 S4 負責；不得做兩套 ledger |
| P4 L0/L1 資料插件生效 | S5（load_pack＋build_director_plan 接 content.ls5-core） | **以 S5 為主實作**；本文件的 data manifest 契約可作為 S5 的驗證細節，creative_binding consumer 只有在 S5 需要第二 consumer 才加，不建第二 loader |
| P5 插件中心證據面 | 無直接對應（S3 只做 receipt） | 由本文件獨立承接，但顯示資料必須來自 P3/S3/S4 的同一份 evidence |
| （不在本文件範圍） | S1 音訊輸出契約＋ASR gate、S2 verdict 收斂 | 由 CORE-AUTONOMY 承接；本文件不重複 |

> 去重後建議順序：S1→S2（防 voice-rate 類）→P1/P2/S3（合流一次）→P3/S4（合流一次）→P4/S5（合流一次）→P5。任何一項若已在另一份文件落地，不得再開第二次實作。

## 5. 明確不要建（Do not build）

1. **第二個插件管理器／第二核心／第二能力清冊／第二推薦引擎**：registry、capability_catalog、plugin_dispatch、plugin_recommend 已是現役唯一層；只擴充，不並建。plugin_recommend 若最終不接線，應退役或標示 internal，不再長第四個推薦路徑。
2. **新插件分類框架／新 kind／L0–L3 level 欄位**：先用既有 5 kinds＋permissions.exec=false＋capabilities 表達；level 只作文檔標籤，除非第一驗收證明不足。
3. **完整沙箱或自製隔離**：現況是程序隔離＋最小 env；Windows 上沒有低成本等價沙箱。先做權限宣告、宿主環境/檔案邊界與審核紀錄；不用「假隔離」宣稱安全。若需限制，重用 windows_process_job.py 的 Job Object 機制，不新增平台。
4. **遠端插件市集／GitHub 自動下載／簽章／TUF／SLSA**：本階段沒有公開發行插件需求；本機可信索引＋pin sha256 已可用。install_url 已存在但不要為它開第二條下載入口；先做 install 路徑的 distribution 檢查（見 P1 可一併收）。
5. **LLM 語意用途發掘／自動安裝/自動啟用新插件**：第一驗收只做確定性資格發掘（P2）；AI 保留創作/語意判斷，不取代可驗證工程程序。
6. **新 DB／新表／效益排行榜**：影響證據放 run receipt/evidence；不為插件另建 stats DB。
7. **重寫 installer bundled bootstrap / plugin host caps / settings snapshot / per-key lock**：已有真實 acceptance 與測試；只修不一致（P1/P3），不重做。
8. **在正式產片路徑新增第四條插件呼叫路徑**：目前已有 A/B/C/D 四條；C 應整併回 registry.run（列為後續小修，不在首驗前冒險改排程母帶），但禁止再加。
9. **把創作卡或插件設定硬編成固定模板**：違反 §13/§20；只加入可追溯資料契約。

## 6. 第一次真實插件生態驗收門檻（建議）

- A1：安裝一個**純資料插件（無 .py）**→ 啟用 → 真實 new-work run 的 KEYFRAMES/CLIPS creative A/B 為 effective，receipt 記 plugin 來源與 digest；**核心只需資料插件與設定，不改程式**。
- A2：安裝第二個 adapter 插件提供既有 stage capability（不同 id、同 capability/role）→ 核心依 discovery 選中（或明確回退並記原因），**不需修改 stage 表**；P0 正式路徑以 flag 控制。
- A3：每個 required plugin 在 receipt 有 installed/loaded/invoked/effective 四態與 fallback/reason；/api/plugins 可見 last_outcome/效果。
- A4：onboarding/plugin centre 推薦與計畫中 0 個 retired／forbidden（ComfyUI、llama.cpp、voai）元件；install 被拒時有明確原因。
- A5：插件契約 177 案（修復 combo drift 後 177/177）＋new-work 33 案＋真實 master ok=true；不以測試數／HTTP 200 代替真實成片。
- A6：一般使用者可從 Studio 看到「這個插件提供什麼、用在哪、最近有沒有生效、為何不能用」；不需要終端機/Git/Python。

## 7. 證據索引

- 工作單本體：development/MAXIMUM-CORE-INTELLIGENCE.md:1-30；正式清冊 next_step：<internal-root>\development\internal task register:353。
- 架構與契約：production/plugin_registry.py（2083 行）、production/plugin_host.py（312）、production/plugin_dispatch.py（80）、production/plugin_deps.py（260）、production/plugin_recommend.py（318）、production/capability_catalog.py（878）、production/creative_binding.py（220）。
- 路由與證據：production/auto_producer.py:114-121,1827-2174,2977-2984；tools/new_work_production.py:113-123,827-1014,1455-1516,1867-1932,2110-2135；tools/scheduled_production.py:101,1433-1477,1523-1620。
- Studio/UI：studio.py:203-210,657-683,1047-1056,2381-2536；web/plugins.js:95-203,211-322,418-423。
- 文件：development/PLUGIN_SDK.md、development/BUNDLED-PLUGIN-ACCEPTANCE.md、development/ACCEPTANCE-100-v214.md、development/CORE-AUTONOMY-RECONCILIATION.md（切片去重對照）、<internal-root>\<internal-handoff>\HANDOVER-INDEX.md（C21–C26 導覽）。
- 研究：<internal-docs>\HARNESS-REUSE-ANALYSIS.md、harness-DESKTOP-ORCHESTRATION.md。
- 實測：插件契約 177 collected／176 passed／1 failed（pytest, 2026-11-30）；new-work＋creative A/B 33 passed；CJK/空白路徑手動 PASS；live registry revision 48（9 plugins／6 enabled）；real run <voice-workdir>-music-final\take2（HEAD 92f8ae0, ok=true, master b03b6f51…）。

> 本文件只做對帳與切片建議；沒有修改任何程式、正式資料、發行或發布。採納與否由正式整合者決定。
