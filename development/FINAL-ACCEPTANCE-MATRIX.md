# FINAL-ACCEPTANCE-MATRIX｜A–E 最終驗收矩陣與停止條件收據（convergence 複驗 @ df6cb65）

- 日期：2026-11-30（Asia/Taipei），第二次 convergence 複驗（v2）
- 受測 host HEAD：`df6cb659094c89f2007353cc71f957136fd2ab18`（branch `<internal-branch>`）；前次矩陣基線為 `7ba9bef1a011dfed0bd803f9f331f3a68720aa9a`（本文件前身 commit `0862c25a82874da91e1bd9bd05aaa744ba3cb3ca`）
- 本輪整合修正：排程中斷續接／stale lock（`df6cb65`，等價 cherry-pick `ea4fe2cc4730a47bcf89b32436eb144bf2c788bb`）、真實局部修復 G5/R3（`782f9ffbb83a22c298df5728bf90cf88d1a3bbc8`）、硬體資源契約 G13（`ffbcb3f21bd64cc15ecb68b6dae1c6c0c3775cf6`／`c25a5e80613debe96c5d8e97b6035e4a9e755947`）、插件作者／output 契約（`d44a8b0a0ed200a6b01b073d09277c0b33978b81`／`b500a623d28e9f28ce2de575c74e9020186e6f68`）
- 性質：**docs-only 驗收文件**。本輪沒有修改產品程式、release、正式母帶、\$LOCALAPPDATA 安裝或已發布 repo；沒有呼叫付費 API；沒有發布。
- 證據標籤：**fresh**＝本輪在 detached `df6cb65` 乾淨驗證樹實際執行；**reused**＝引用既有報告／收據並核對 sha256。原始探針記錄：`<local-workspace>\final-acceptance-fresh-v2\evidence\PROBE-NOTES-v2.md`；結構化索引：同目錄 `MATRIX-EVIDENCE-v2.json`。
- 探針環境：Studio 18646 關閉；資料根使用 `<data-dir>/plugins` 的唯讀複本（`<local-workspace>\final-acceptance-fresh-v2\data`），避免 probe 寫入正式 registry；正式 `<data-dir>/receipts.sqlite3` 與 plugins state 由 probe 前後核對確認未變。

## 0. 結論先看

| 項 | 主題 | 判定 | 一句話 |
|---|---|---|---|
| **A** | 不依賴外部 API 的製片工程能力 | **PASS** | 100/100 dev-env 驗收、插件生態 9 PASS／1 PARTIAL、真實母帶 `b03b6f51…`／`c7a53414…`、排程正式鏈與更新回退均有收據；G13 資源宣告／preflight／正式 manifest refresh 已補，fresh 排程 probe 亦通過。 |
| **B** | 本地模型真實自主創作 | **BLOCKED** | 本地有供應鏈 CLEAN 的 GGUF，但沒有合規且已整合的文字創作 runtime（llama.cpp 已退役、工作單禁止重引入）；provider 路徑仍被 `max_cost=0`／失效 key／無 gemini 阻擋。本輪與既有 dry-run 都未產生任何故事或母帶。 |
| **C** | 核心自主發掘／組合／控制／校正插件 | **PASS（殘留 G7）** | P1–P5、多插件真實 run、純資料插件／模型設定插件零核心改動；**R3 真實局部修復已補真**：單一 corrupt 鏡頭只重算 CLIPS→ASSEMBLE→QC、上游 sha/mtime 不變、母帶回復 `b03b6f51…`、9/9 PASS，中斷後 lease 到期 resume；R7（效果≠品質）仍未驗。 |
| **D** | 無人值守自主產片 | **PARTIAL（工程面 PASS；自主新作 BLOCKED by G1/B）** | G3/R4 已由 `df6cb65` 修正並 fresh 重驗：kill 後立即重跑自動回收 dead-pid lock、從 ANIMATION 續接、已提交 4 stage 不重做、母帶 `9de17535…` 位元相同；活躍 runner 重複觸發仍拒絕、完成後 SKIP。**唯一 D 缺口是排程仍只重做固定已核准素材（G2）；自主新作需要 B。** |
| **E** | 雲端 API 暫停 | **PASS** | openai enabled 但 `max_cost=0`、無 gemini、voai／comfy 政策暫停或已退役；fresh 排程收據 `studio_used=false、comfy_used=false、llama_used=false`；未送 HTTP、未扣費。 |

**阻擋條件**：進入「the series」自主創作的**唯一外部硬阻擋仍是 B**——沒有已整合且驗證過的本機創作 runtime，也沒有已授權的 provider。這是授權／整合決策，不是再寫功能可解。
**停止條件**：本輪三項非 API 阻擋（G3/R4、G5/R3、G13）已關閉並有 fresh／可重現證據；A／C 已達 PASS，D 工程面已 PASS，E PASS。**判定停止條件成立：停止非必要開發**；下一步只剩 B 授權、既有的每日入口啟用（G2，不需新功能）與少量非阻擋殘留的收尾。

---

## 1. 基準、方法與證據等級

- 只使用既有報告／收據、程式實際行為與本輪低成本 fresh 探針；不以測試數、插件數、HTTP 200、DONE 狀態或 dev-agent 代寫冒充成果。
- 既有報告的環境邊界沿用原文：dev-env（非乾淨 Windows）、隔離安裝根、未驗真實 GPU 跨機／休眠喚醒／防毒／雲端 E2E。
- fresh 探針在 detached `df6cb65` 的乾淨驗證樹執行；工作樹本身在探針期間 clean（僅 `?? .pytest-tmp/`）。
- 正式資料邊界：`<data-dir>/plugins\state.json` sha256 `41d7d618453fda85…`（rev 68）、mtime `2026-11-30T05:49:31.9Z`；`<data-dir>/receipts.sqlite3` mtime `2026-11-29T15:17:24.7Z`；兩者在 probe 前後相同。隔離複本的 telemetry 有寫入（屬 probe 預期），正式資料未寫。
- 並行註記：本輪期間 host 分支上的 convergence 修正已由其他工作者提交；本輪只讀取、只新增本文件，未改其程式。

---

## 2. A–E 判定與證據

### 2.1 A｜不依賴外部 API 的製片工程能力 — **PASS**

| 證據（reused／fresh） | 路徑 | sha256／摘要 | 證明什麼 |
|---|---|---|---|
| reused | `development/ACCEPTANCE-100-v218.md` | `4b498127fd6078de…` | 2.1.8 候選 o 於隔離 dev-env **100/100 PASS、0 FAIL、0 BLOCKED**；輪次：`<acceptance-workdir>\v218\results-100.json`（`7bf6bb17c36c6994…`，100 rounds 全 PASS）。 |
| reused | `development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md` | `395392bce24382ec…` | 插件生態 **9 PASS／1 PARTIAL／0 FAIL**；情境 5 真實多插件新作 run 155.5 s，master `c7a53414a1f4e3c1…`、857,605 B、180 frames。 |
| reused | `development/VOICE-MUSIC-FINAL.md`／`RESULT-final-master.md` | `df1d72c3b9e1816…`／`39e0da6b2820d8a…` | current master `b03b6f51…`、2,079,972 B、10.583 s／254 frames、1080×1920、bt709、AAC 48 kHz mono、verdict 9/9 PASS、音樂床＋ducking、ASR。 |
| reused | `RESULT-scheduled-voice-verdict.md` | `179bf3f767a5e07b…` | 排程正式鏈（Studio 關閉）六 checks 全 PASS、master `9de17535…`、辨識 advisory mean 0.773／max 0.833。 |
| reused | `RESULT-content-pack-clamp.md`；修正 `175e8b7` | `c375edcd89a07db0…`；real-validation `3560d7753877d6f8…` | R1（content pack cut 範圍與鏡長規劃不一致）已修正；style-less 長故事＋shipped pack 由 FAIL 變 PASS。 |
| reused | `development/UPDATE-ROLLBACK-ACCEPTANCE.md`；`development/BUNDLED-PLUGIN-ACCEPTANCE.md` | `6dec7352f474af50…`；`1a327b4860573505…` | 更新／回退／失敗安全 117/117 PASS、4 項低嚴重度殘留；npr 1.2.0／blender 0.4.0 真實 render 與 fail-closed。 |
| reused | `RESULT-hardware-admission-fix.md`（G13） | `ad68534b45fe6b26…`；formal refresh `3374743edf985395…`；gate `e0b691a72e1b0acb…` | voice 宣告 `vram_gib=8`／`max_mem_mb=12288`、npr 0/512、blender 1/1024、asr 0/1024；effective contract＝max(declared, measured)；run 前 preflight fail-closed；正式 registry 以 `update_plugin` manifest-only refresh：state rev 68、sha `41d7d618…`、P0 identity 三 stage 全 true、可執行檔位元不變；S1 gate 讀到 voice output 契約（48000／mono／wav）且 pass。 |
| **fresh** | 乾淨 `df6cb65` 樹、Studio 關閉、隔離 registry | 收據 `a4e205aa89da4122…`；master `9de17535…` | 排程正式鏈 exit 0、12.0 s／288 frames、六 checks PASS、ffprobe／full decode PASS；證明現行 HEAD 的離線產片路徑未回歸。 |
| reused | `RESULT-manifest-output-contract.md`／`development/PLUGIN-AUTHORING-ACCEPTANCE.md` | `8c04cdccfb019aed…`／`b30ff8f622dd1491…` | manifest `output` additive 契約、voice staging 宣告、純資料創作包與模型設定插件零核心改動；正式 voice manifest 已由 G13 refresh 帶上 output 契約。 |

**NOT proven（A）**：乾淨 Windows／新標準使用者／Windows Sandbox、休眠喚醒、防毒、Real GPU 跨機重現；G13 未做 OOM／功耗／溫度／PCIe／swap 注入或冷啟改善（voice 27–28 s／行、ACE-Step ~30 s）；npr／blender／asr 尚無 `output` 契約（G9）；CJK／空格／長路徑端到端未驗（G8）。

### 2.2 B｜本地模型真實自主創作 — **BLOCKED**

| 證據（reused／fresh） | 路徑／查詢 | 摘要 |
|---|---|---|
| reused | `development/CREATIVE-PROVIDER-EVIDENCE.md`（`13c973db00503b35…`）§4 | 兩個本機 dry-run 皆 **BLOCKED、exit 2**：`CREATIVE_BLOCKED`／`COST_LIMIT`（estimate 1 分、max_cost=0）；未產生 story／master；`receipts.sqlite3` 位元不變；未送 HTTP、未解密重試 key。 |
| **fresh** | `provider_preferences_v1`（唯讀） | openai enabled=1、**max_cost=0**、key present（先前稽核 401，未重試）；voai enabled=1、max_cost=10（政策暫停）；comfy enabled=1、max_cost=500（已退役）；**無 gemini**。 |
| reused | `development/LOCAL-CREATIVE-CAPABILITY.md`（`7bc93467e568f317…`）、`development/DAILY-PRODUCTION-TASK.md`（`ba29e48201594323…`） | 四層證據：盤上有 CLEAN GGUF（2.55–18.07 GiB）；唯一可載入 runtime 是已退役且禁止重引入的 llama.cpp；transformers venv 無完整 HF 格式文字模型；介面只有暫停 provider 與工作單禁止代寫的 dev-agent CLI；`agent.external-cli` 已安裝但不可作創作替代。每日 runner 在 provider 未解鎖時只 exit 2、不產片；`LS5 Daily Production` 未建立。 |

**判定理由**：B 要求「本地模型真實自主創作，不得由開發代理代寫或固定模板冒充」。目前正式路徑既無已整合的本地創作 runtime，也無有效 provider；任何「故事」都只能來自既有固定 spec／模板。故 **BLOCKED，沒有任何成功創作樣本可列證據**。
**NOT proven（B）**：本地模型在現有硬體／時間預算內的可交付品質；provider 解鎖後的真實 usage／計費；本地 runtime 與既有 plugin／contract 的整合。

### 2.3 C｜核心自主發掘／組合／控制／校正插件 — **PASS（殘留 G7）**

| 證據（reused／fresh） | 路徑 | sha256／摘要 | 證明什麼 |
|---|---|---|---|
| reused | `development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md` | `395392bce24382ec…` | 情境 1、2、3、4、5、6、7、9、10 PASS；純 L0 內容插件免程式碼、creative A/B effective、多插件真實 run、gate 擋下 16k 作廢 take、停用後 discovery 回退＋rollback、插件中心／API、退役 gate。情境 8 PARTIAL 已由 R4 fresh 補上（D）。 |
| reused | P1–P5 文件 | `RESULT-capability-discovery-v1.md` `42ea02f876bb4c03…`；`RESULT-plugin-effectiveness.md` `2982262f68b0d685…`；`RESULT-content-pack-consumer.md` `bac499cc59c76b38…`；`RESULT-plugin-centre-evidence.md` `da1f185c66dd7eaf…`；`development/PLUGIN_SDK.md` `818d92547ca5d023…` | 能力身分表／退役閘門、確定性候選鏈與 dispatch 回退、installed→loaded→invoked→effective 帳本、L0/L1 內容包生效、插件中心證據面。 |
| reused | 真實局部修復（G5/R3）`RESULT-local-repair.md``50b6b1e5441564fd…`；`782f9ff` | scenario A `26cd71169211ae26…`；scenario B `e181a28d42863fcd…`；detached head-check `e39dd4999f2d6478…` | clone accepted take1，截斷 `CLIPS:shot-02`（a39a6b60…，2048 B）→ repair **9.62 s、25/25 checks PASS**：只跑 **CLIPS→ASSEMBLE→QC**，AUDIO_PREP／SUBTITLES／KEYFRAMES 未執行；18 個受監控上游檔 sha＋mtime 不變；修復 clip 回復 `56f57314…`、master 回復 `b03b6f51…`、verdict 9/9 PASS；corrupt bytes 進 quarantine。中斷版：kill 後 job 留 RUNNING＋lease、母帶未破；立即重跑 `REPAIR_LEASE_HELD` exit 2；lease 117.48 s 到期後同一命令 resume 10.97 s，仍只跑 CLIPS→ASSEMBLE→QC，母帶／verdict 回復 PASS。 |
| reused | 純資料／模型設定插件（d44a8b0／b500a62） | `development/PLUGIN-AUTHORING-ACCEPTANCE.md` `b30ff8f622dd1491…`；`RESULT-manifest-output-contract.md` `8c04cdccfb019aed…` | 新 `content.night-market` skill-pack 未改核心即改變 DirectorPlan／creative provenance；`voice.voxcpm2-cpu` 只靠 manifest settings 成為同 capability 候選；manifest `output` additive 契約（absence 與 baseline golden 位元相同）。 |
| **fresh** | `df6cb65` 驗證樹 | `tests/test_local_repair.py`＋`tests/test_plugin_resources.py` **39 passed in 1.85s** | R3 修復 orchestration 與 G13 資源契約在 host HEAD 全綠（測試為輔助，不是判定替代）。 |

**NOT proven（C，殘留）**：
1. **R7 效果≠品質**：`effective` 只代表輸出改變（A/B sha 不同或 RGB delta），不證明「變好」；ASR 量測型 effect 一律 unknown。
2. **用途發掘是確定性，不是語意推導**：P2 自述「確定性資格發掘（非語意 LLM）」；核心以 catalog stage／role／alternatives 為界，不從插件知識自行推導未指定的新用途。
3. **KEYFRAMES 級真實 shot 修復未跑**：本輪真實案例是 CLIPS 級（該 take 的 KEYFRAMES 以 clips 形式 materialize）；程式路徑支援 shot 級但缺真實 keyframe 檔案例。
4. **sub-stage 續接未做**：ANIMATION／EDIT 中途被殺會整段重跑該 stage（前置已 commit 的 stage 不重做）；多鏡批次修復、跨 run 修復未驗。

### 2.4 D｜無人值守自主產片 — **PARTIAL（工程面 PASS；自主新作 BLOCKED by G1/B）**

| 證據（reused／fresh） | 路徑／狀態 | 摘要 |
|---|---|---|
| **fresh** | Windows 工作「LS5 Scheduled Production」 | Ready；LastRun 2026-11-30 09:00:01、LastResult=0、NextRun 2026-12-01 09:00；執行 `tools\Scheduled-Production.cmd`。 |
| **fresh** | Studio 18646 | UNREACHABLE（關閉）。 |
| **fresh** | P1：1.4 s kill（ANIMATION）→ **立即重跑，不刪 lock** | lock pid 12172 已死；重跑 `LOCK recovered reason=owner-dead age_s=11.082`、`resume mode=resumed attempt=2 start_stage=ANIMATION skipped=[STORY,SCRIPT,STORYBOARD,SOUND]`、exit 0、wall 8.52 s；master `9de17535…`、613,641 B、288 frames、12.0 s、六 checks PASS；收據 `resume` block 帶 `lock_recovered`；`studio_used=false／comfy_used=false／llama_used=false`。 |
| **fresh** | P1 已提交 stage 不重做 | 6 個已提交產物（audio 5 檔＋audio-contract.json）sha256／bytes／mtime **6/6 前後相同**；第二輪 log 只有 `RESUME skip stage=STORY/SCRIPT/STORYBOARD/SOUND (committed)`；`resume-state.json` 在收據寫入後移除。 |
| **fresh** | P2：活躍 runner 重複觸發 | lock pid 11812（owner alive）時第二次觸發：`FAIL stage=LOCK failure=run_locked … (owner-alive, 1s old)`、exit 1、lock 未被刪；第一支 run exit 0、master 同 sha；完成後再觸發 SKIP exit 0、master mtime 不變。 |
| **fresh** | P3：完成後重跑 | SKIP exit 0、master mtime 與 receipt sha 不變。 |
| **fresh** | P4：fresh 測試 `df6cb65` | `tests/test_scheduled_production.py` **27 passed in 24.43s**。 |
| reused | `RESULT-resume-stale-lock.md`（`9ba64333f6c9c288…`；`df6cb65`／`ea4fe2c`） | 修正前：dead pid lock 依 2 h 年齡才回收、無 checkpoint、中斷只能整段重做；修正後另有 13 個新測試、真實 probe（1.3 s／2.6 s kill→resume、活躍鎖拒絕、完成 SKIP）與 lock CAS 證據。 |
| **fresh** | 來源目錄／排程新作 | 排程來源仍是固定已核准 internal sample 包（18 files，最新 2026-11-29 18:02）；09:00 觸發後預設 out-root 無新 run（推論 SKIP）。`LS5 Daily Production` **不存在**；`tools/daily_production.py` 存在但 provider 未解鎖時 exit 2 不產片。 |
| reused | 手動真實新作（非排程） | `<local-workspace>\scheduled-voice-verdict\new-work-take\receipt.json`：159.3 s、254 frames／10.583 s、verdict 9/9、master `db219fc3…`；由工作者以既有 story spec 啟動，不是排程自主。 |

**判定理由**：D 的工程面（排程觸發、Studio 關閉、可播母帶、中斷續接、原子保留、重複觸發拒絕、完成 SKIP）已由本輪 fresh 全部重驗通過，R4 關閉；但「自主產片」要求新作，而唯一在跑的排程只重做同一份已核准素材，新作被 B 阻擋、且每日入口尚未接上（G2）。故 **PARTIAL，不得宣稱「無人值守自主產片」已達成**。
**NOT proven（D）**：排程產生新作品（需 B＋G2 啟用）；多日連續無人值守；GPU 競爭下的長時間可靠性。G4（正式 telemetry 揭露）與 G11（Managed Production LastResult 根因）已於 §5.3 對帳，不再是判定未知項，只留文件／營運殘留。

### 2.5 E｜雲端 API 暫停 — **PASS**

| 證據（fresh／reused） | 路徑 | 摘要 |
|---|---|---|
| **fresh** | `provider_preferences_v1`（唯讀） | openai 1／0、voai 1／10（暫停）、comfy 1／500（退役）；無 gemini。 |
| reused | `development/CREATIVE-PROVIDER-EVIDENCE.md` §4 | dry-run 在 `COST_LIMIT` 即停；未送 HTTP、未解密 key、未提高上限、未呼叫 `agent.external-cli`；正式 DB 位元不變。 |
| reused | `development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md` 情境 10＋S5 收據 | 退役元件 install／select／resolve／dispatch／recommend 全拒；fresh run `comfyui_used=false、llama_cpp_used=false、paid_calls=0`；排程收據 `comfy_used=false、llama_used=false`。 |
| **fresh** | P1／P2 收據 | `studio_used=false、comfy_used=false、llama_used=false`；無 provider 呼叫、無外部 CLI 調用。 |

**NOT proven（E）**：暫停解除後的真實 provider 成功路徑、usage／計費、費率控制；本輪依指示未測試金鑰／額度。

---

## 3. 本輪 fresh 探針 vs 重用

| 面向 | 本輪 fresh（detached `df6cb65`） | 重用並核對 |
|---|---|---|
| 排程中斷→立即重跑 | P1：owner-dead lock 自動回收、resume at ANIMATION、4 stage skipped、母帶 `9de17535…` 位元相同、6/6 committed 產物不變、exit 0 | `RESULT-resume-stale-lock.md`（`9ba64333…`）之 P1/P2 |
| 活躍／完成狀態 | P2：owner-alive duplicate exit 1 `run_locked`；完成後 SKIP、母帶 mtime／收據不變 | 同上 P3；既有 S2 SKIP |
| Studio 關閉＋正式母帶 | P1：12.0 s／288 frames、六 checks、ffprobe decode PASS | `RESULT-scheduled-voice-verdict.md`、`b03b6f51…` |
| 真實局部修復（C） | 未重跑（時間成本），fresh 39 tests 綠 | scenario A／B 收據（`26cd7116…`／`e181a28d…`）、`RESULT-local-repair.md` |
| 硬體契約（A） | 未重跑 GPU，fresh 39 tests 綠 | formal refresh `3374743e…`、`s1-gate.json`、`RESULT-hardware-admission-fix.md` |
| 測試 | P4：27 scheduled pass；39 repair/resources pass | 各修正文件之完整回歸表 |
| 正式資料 | 前後 state `41d7d618…`／receipts DB mtime 不變；isolated telemetry 寫入 | — |
| 排程新作 | 無（SKIP；daily 未建立） | 手動 new-work-take `db219fc3…`（非排程） |

**收據 sha（fresh）**：interrupt receipt `a4e205aa89da4122…`；lock-recovery.log `6307883707195003…`；interrupt-before `0a9db8359004584f…`；interrupt-after `c97de520f021a49f…`；committed compare `114ace842913e09e…`；dup receipt `a7c9ec9ba41bf61d…`。完整清單見 `PROBE-NOTES-v2.md`。

---

## 4. 停止條件收據（convergence status）

### 4.1 判定

- **三項非 API 阻擋已關閉**：G3／R4（`df6cb65` 排程中斷續接＋dead-pid lock 自動回收）、G5／R3（`782f9ff` 真實局部修復＋中斷 lease resume）、G13（`ffbcb3f`／`c25a5e8` 資源宣告／preflight／正式 manifest refresh）。本輪 fresh 探針與 27＋39 tests 在 `df6cb65` 上重驗通過。
- **A／C 已達 PASS，D 工程面 PASS，E PASS**；剩餘唯一外部硬阻擋是 **B**（本地創作模型／已授權 provider）。
- **停止非必要開發：成立。** 自本文件起不再為驗收新增插件、功能、並行核心、UI 重設計、額外驗收框架或第二套產線；不以更多測試數延長開發；不重開已關閉決策。
- **但「完全無人值守」前仍有非阻擋殘留**（不改變 A–E 判定）：G2 每日新作入口尚未啟用（屬資料／排程設定，不需新程式）、G4 正式 telemetry 寫入宣稱需更新、G11／G12 為既有環境／資料對帳項目，G6／G7／G8／G9 為品質／相容性殘留。這些不得成為再開功能開發的理由。

### 4.2 下一步必要動作（依序）

1. **解鎖 B（唯一外部阻擋）**：二選一並留下授權收據——
   - 雲端：Studio 服務設定填入**有效且已授權**的 OpenAI／Gemini key，`max_cost` 調到高於單次估算（目前 2 鏡估算 1–2 分）；或
   - 本地：把已安全快取 CLEAN 的本機模型整合成**單一、既有契約**的創作 runtime，並先跑一次真實 story 產出；**不得**用 `agent.external-cli`（開發代理 CLI）冒充本地創作。
2. **B 解鎖後立刻做一次真實 E2E 自主新作**：provider／本地 runtime → story spec → `tools/new_work_production.py run` → 可播 master；Studio 關閉、隔離 run dir、記錄 creative source／operation_id／usage／cost、delivery verdict、ASR；驗證沒有重複扣費與 dev-agent handoff。此為 B 由 BLOCKED 轉 PASS 的唯一有效證據。
3. **啟用既有的每日入口（G2，不需新程式）**：`tools/daily_production.py` 已接 provider story → formal new-work → daily receipt；provider 解鎖後以既有註冊腳本建立 `LS5 Daily Production`，驗證隔日產生**新作品**而非 SKIP、同日重跑 `ALREADY_PRODUCED`、不重複計費。若正式資料／排程變更需授權，依既有閘門辦理。
4. **the series首集（受控）**：2–3 完成後跑一集受控自主產片，人工試聽／驗收交付 verdict 與語意品質；通過後才進入長時間無人值守。
5. **長跑前的 bounded 收尾（非阻擋，可排程）**：對帳 G11（`LS5 Managed Production` LastResult=1 根因）與 G12（未對帳 UNKNOWN GPU 操作 `5367504f-…`）；補 G8 CJK／空格／長路徑 E2E、G9 npr／blender／asr 的 `output` 契約與 voice worker 模型供應鏈檢查；更新 G4 正式 telemetry 寫入揭露。這些是既有管線／資料收尾，不新增能力。
6. **不要做**：不再新增插件種類／第二產線／平行核心／新 UI 大改；不恢復 ComfyUI／llama.cpp／voai；不把測試數、HTTP 200、DONE 當 A–E 通過；不為延長開發重跑重型 100 輪 harness。

### 4.3 若 B 無法授權

專案維持 **B BLOCKED、D PARTIAL**；工程面已完成 convergence，再擴充功能不會解除創作來源阻擋。應停止非必要開發，待使用者／owner 決定授權路徑（provider 或本地 runtime 例外）。

---

## 5. 本輪關閉與剩餘缺口

### 5.1 本輪關閉（附殘留）

| 缺口 | 關閉證據 | 殘留（不改變關閉判定） |
|---|---|---|
| **G3／R4** 排程中斷無續接、stale lock 2 h | `df6cb65`／`ea4fe2c`；`RESULT-resume-stale-lock.md`（`9ba64333…`）；fresh P1：owner-dead 回收、resume at ANIMATION、4 stage skipped、母帶位元相同；P2：owner-alive 拒絕、完成 SKIP；27 tests passed | stage 級續接（非 sub-stage）；ANIMATION／EDIT 中途被殺整段重跑該 stage；hard-age 2 h 對「看似存活」owner 的理論競態；單機檔案鎖，不支援多主機共用 out-root；身份不可讀時保守視為存活。 |
| **G5／R3** 只有測試級局部修復 | `782f9ff`；`RESULT-local-repair.md`（`50b6b1e5…`）；scenario A 9.62 s／25 checks：只跑 CLIPS→ASSEMBLE→QC、18 上游檔不變、母帶 `b03b6f51…`、9/9 PASS；scenario B：`REPAIR_LEASE_HELD` 後 lease resume 10.97 s、母帶保留 | R7 效果≠品質仍未驗；KEYFRAMES 級真實案例待有 keyframe 檔的 run；ASSEMBLE／QC 中斷未另注入；多鏡批次／跨 run 修復未驗。 |
| **G13** 資源宣告與實測落差、無 preflight、正式 manifest 舊宣告 | `ffbcb3f`／`c25a5e8`；`RESULT-hardware-admission-fix.md`（`ad68534b…`）；formal refresh `3374743e…`；state rev 68、voice 8 GiB／12288＋output、npr 0/512、blender 1/1024、asr 0/1024；P0 identity true；S1 gate pass；32 tests | 無 OOM／功耗／溫度／PCIe／swap 實測；cold start 未改（voice 27–28 s／行、ACE-Step ~30 s）；npr／blender／asr 只有資源宣告、無 output 契約（G9）；runtime RAM admission 仍 advisory。 |

### 5.2 剩餘重大缺陷／缺口（非外觀；依阻擋性排序）

- **G1（P0，外部硬阻擋）沒有可用的創作來源＝B**：本地創作 runtime 未整合、provider 暫停。沒有它，排程只能重播固定 internal sample 素材。證據：§2.2。
- **G2（P0，啟用而非新功能）排程不是「自主新作」**：唯一在跑的 `LS5 Scheduled Production` 來源自 11-29 未變、09:00 觸發為 SKIP；`LS5 Daily Production` 不存在。`tools/daily_production.py` 已存在，B 解鎖後以既有入口接上即可（§4.2-3）。證據：§2.4。
- **G4（P1，文件／揭露；已對帳）正式 plugin telemetry 寫入**：`<data-dir>/plugins\state.json` 的 `last_outcome`／`revision` 由 `production/output_sanity.resolve_transcriber` → `production/plugin_dispatch.dispatch` → `production/plugin_registry.record_outcome`／`_save_state` 在每次 plugin 呼叫後寫入（排程鏈是 QC 的 ASR；成功或已載入的終止失敗各記一次，每次 `_save_state` revision+1）。這是 P3 刻意 additive 的證據面，屬授權排程入口的預期行為，但先前收據未揭露；「正式資料零寫入」只在 `--data-dir` 指向唯讀複本時成立（S2 與本輪 probe 即如此），**不是 P3 之後行為改變**。已修正 `tools/scheduled_production.py` 的錯誤宣稱與 `--data-dir` 說明；完整寫入者鏈路與證據見 `development/OPERATIONAL-RECONCILIATION.md` §G4。殘留：run 收據仍未列出正式寫入（建議 additive 欄位，未實作）。
- **G6（P1）B 解鎖後仍有創作品質缺口**：npr／blender 內建 internal sample 樣板場景、voice 單一音色；資料型 `content.night-market` 可換風格、`voice.voxcpm2-cpu` 可換 device／timesteps，但不等於場景與音色的可交付多樣性。證據：`development/CREATIVE-PROVIDER-EVIDENCE.md` §6、`PLUGIN-AUTHORING-ACCEPTANCE.md`。
- **G7（P1）效果≠品質（R7）**：`effective` 只證明輸出改變；交付 verdict 仍缺語意／美學判斷，最終母帶 line3 ASR 0.182 尚未人工試聽確認。證據：`RESULT-plugin-effectiveness.md`、`RESULT-final-master.md`。
- **G8（P1）CJK／空格／長路徑端到端未驗（缺口 #12）**：the series的專案名與素材是中文；目前只有 ASCII 隔離根。
- **G9（P1，部分關閉）manifest `output` 契約只到 voice；模型供應鏈未覆蓋 voice worker**：正式 voice manifest 已有 output（G13 refresh）；npr／blender／asr 仍無；`production/queue_voice.py` 等未見 model supply chain guard 呼叫。證據：§2.1 表、installed manifest 檢查。
- **G10（P2，已稽核）兩個 producer path 並存**：真正是兩套 stage machine——`production/auto_producer.py`（Studio queue／lease／resume；`tools/new_work_production.py` 只是呼叫 `auto_producer.run_job` 的 orchestration client，不是第三套）與 `tools/scheduled_production.py`（Task Scheduler、不可變已核准來源）。兩者共用 `assemble_comfy`／`output_sanity`／`review_video_qc`／`creative_binding`／`plugin_host`／`plugin_registry` 等底層，重複集中在 2 套 lock／resume／receipt／QC 編排，不是重複業務邏輯。建議保留兩者（契約不同：可變 queue vs 不可變來源；QC 政策因音訊來源而異），只做 bounded 整併：把 delivery-QC 記錄抽成單一 helper 並加 parity test；本輪不實作。詳見 `development/OPERATIONAL-RECONCILIATION.md` §G10。
- **G11（P2，已查根因並補證據）`LS5 Managed Production` LastResult=1**：不是啟動失敗，也不是產品缺陷。09:44:17 開機後 logon trigger 於 09:44:28 由 `Start-HostAdmission.ps1` 成功啟動 Studio（PID 7792／9304 在 10:24 仍服務 18646、父程序 9272 即任務的 powershell wrapper）；11:03:42 並行驗收工作者（session `9633d30f-…`）把這兩個 Studio 程序誤認成自己測試的殘留，執行 `taskkill /PID 7792 /T /F`、`taskkill /PID 9304 /T /F` 殺掉；wrapper 最後一行 `exit $LASTEXITCODE` 把被殺子程序的 exit code 1 回報成任務結果，故 LastResult=1。已在此 worktree 以受控 stub 重現「子程序被 taskkill → wrapper exit 1」。已補 `Start-HostAdmission.ps1` 啟動／結束 evidence log（`%LOCALAPPDATA%\LS5\logs\managed-production.log`）以便下次不必再從 session 反推。殘留：任務只有 logon trigger、無自動重啟／健康監看；LastResult 不是這個長駐服務的健康訊號；驗收程序不得用 cmdline／port 誤殺既有服務（須核對 parent／建立時間／擁有者）。詳見 `development/OPERATIONAL-RECONCILIATION.md` §G11。
- **G12（P2，已對帳；非正式資料遺失）UNKNOWN GPU 操作 `5367504f-…`**：該記錄只在**機器級** host ledger `%LOCALAPPDATA%\LS5\host-admission.sqlite3` 的 `host_active`（kind=gpu、parent `ce5134a6-…`），正式 `<data-dir>/receipts.sqlite3` 60 張表查無 op／parent（0 命中），所以不是「正式資料有未對帳操作」。`ORIGINAL_RECEIPT_UNREADABLE`＝登記的 receipt store 路徑（`<voice-workdir>-qc-sensevoice-v1\…\receipts.sqlite3`）與其整個本機測試 worktree 已被刪除，不是內容毀損；**同一原始 receipt store 的封存副本存在**：`<internal-root>_Backups\<archive>\07_Test_Artifacts\a former voice-QC package\a former test work-ep02-continuous-qc-20261124\data\receipts.sqlite3`（sha256 `f11270d9…`，90,112 B），其中 `gpu_operations_v1` 顯示該 op `is_active=0、outcome=COMPLETED`、`local_review_leases_v1`＋`gpu_reservation_parents_v1`（parent `ce5134a6-…`）齊備。原操作是 2026-11-24 的本機 vision review GPU lease（`gpu_guard.GPUResourceGuard.admit_local_review`；parent log 為 Qwen3.8-27B llama.cpp vision server），判讀證據（decision／qwen／gemma／speech dual 結果）仍在封存目錄。**結論：非正式資料遺失、非未知失敗，是已 COMPLETED 的本機操作其 live receipt 被刪、封存副本仍在；不重送。** 依工作單保留原租約與 paused admission（未修改）。若日後要清除，須以封存副本為證據的授權一次性 settlement。詳見 `development/OPERATIONAL-RECONCILIATION.md` §G12。

### 5.3 營運對帳（2026-11-30 追加，不改變 A–E 判定）

- **G11 根因：不是產品缺陷、不是啟動失敗。** 09:44 的 Studio 由任務成功啟動並服務到 11:03；11:03:42 被並行驗收工作者當成自己測試殘留而 `taskkill /PID 7792 /T /F`／`/PID 9304`，wrapper 的 `exit $LASTEXITCODE` 把被殺程序 exit 1 回報成 LastResult=1。已補啟動／結束 evidence log；殘留是「任務沒有健康監看／自動重啟」與「驗收清理不得誤殺既有服務」的營運紀律。
- **G12 對帳：非正式資料遺失，也非未知失敗。** op 只在機器級 host ledger；已 COMPLETED（封存原始 receipt store 可讀），live receipt 隨本機測試 worktree 刪除；正式 receipts DB 0 命中。依工作單保留原租約、paused admission、不重送；清除需以封存副本為證據的授權一次性 settlement。
- **G4 揭露：** 正式 plugin registry `last_outcome` 寫入是 P3 刻意行為，只在 `--data-dir` 為可寫 registry 時發生；S2／本輪 probe 用唯讀複本故「零寫入」成立，非行為改變。已修正排程 runner 的錯誤宣稱；run 收據仍建議補 additive 正式寫入欄位（未實作）。
- **G10 稽核：** 兩條 producer path 的共用面在底層 delivery／QC primitive，重複在 lock／resume／receipt／QC 編排；建議保留兩者，只做 bounded delivery-QC helper 整併＋parity test（本輪不實作）。
- 完整證據、sha256、重現步驟與殘留：`development/OPERATIONAL-RECONCILIATION.md`。

---

## 6. 邊界與未驗證（不得以本文件宣稱已通過）

- 環境：dev-env（非乾淨 Windows）；未驗乾淨 Windows／新標準使用者／Windows Sandbox／防毒／真實斷電／休眠喚醒／GPU 跨機重現。
- 雲端：未驗 provider 成功路徑、usage 計費、費率控制；本輪依指示不測試金鑰與額度。
- 語意／美學：未建立自動判斷；ASR 只是可辨識性量測，不是藝術品質。
- 本輪 fresh 探針使用 detached `df6cb65` 乾淨樹與隔離資料根；正式 `receipts.sqlite3` 與 plugins state 未寫；隔離複本只有 telemetry 寫入；探針樹已於跑完後移除（重建命令：`git -C <baseline> worktree add --detach <path> df6cb65`）。
- 未修改產品程式；本輪唯一 repo 變更為本文件（docs-only，commit 以明確 pathspec 只含本檔）。

---

## 附錄 A｜fresh 探針清單（`df6cb65`）

| # | 探針 | 結果 |
|---|---|---|
| P1 | 1.4 s taskkill（ANIMATION）→立即重跑（不刪 lock） | `owner-dead` 自動回收、resume at ANIMATION、4 stage skipped、exit 0、8.52 s、母帶 `9de17535…` 位元相同、6/6 已提交產物 sha/bytes/mtime 不變、收據 `resume.lock_recovered` 完整 |
| P2 | 活躍 runner（lock pid 11812 owner-alive）時重複觸發 | exit 1 `run_locked owner-alive`、lock 保留；第一支 run exit 0；完成後 SKIP exit 0、母帶 mtime 不變 |
| P3 | 完成後重跑 | SKIP、master 與 receipt 不變 |
| P4 | HOST HEAD 測試 | `tests/test_scheduled_production.py` 27 passed（24.43 s）；`test_local_repair.py`＋`test_plugin_resources.py` 39 passed（1.85 s） |
| P5 | 正式資料核對 | state `41d7d618…` rev 68／receipts DB mtime 不變；Studio 關閉 |

完整原始輸出與 sha256：`<local-workspace>\final-acceptance-fresh-v2\evidence\PROBE-NOTES-v2.md`、`MATRIX-EVIDENCE-v2.json`。

## 附錄 B｜本輪未修改清單

- 未改 `production/`、`tools/`、`tests/`、`studio.py`、release／publish／UI；未改 `<data-dir>` 的 receipts DB 或已驗收母帶。
- 未建立／未啟用任何 Windows 工作；未重啟 Studio 18646；未呼叫付費 API。
- 本輪唯一 repo 變更為本文件（docs-only，commit 以明確 pathspec 只含本檔）。
