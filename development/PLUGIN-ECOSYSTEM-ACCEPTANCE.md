# PLUGIN-ECOSYSTEM-ACCEPTANCE｜v2.1.8（host HEAD b85c631）插件生態驗收

- 日期：2026-11-30（Asia/Taipei）
- 受測：host worktree <integrated-worktree> @ b85c63198da9b771cd0d600389ef4f11b3a65462（branch <internal-branch>）；已安裝出貨包 v2.1.8（<local-workspace>\release-verify-218\inst3，build 2.1.8-release-20261201o，BUILD source commit = b85c631）
- 性質：隔離驗收。**沒有修改 core、release、正式資料 <data-dir>、accepted masters 或 published repo**；沒有 release／publish；沒有付費 API；沒有跑 100 輪重型 harness。
- 證據根：<local-workspace>\plugin-ecosystem-acceptance\（本機，不進 commit）；索引 EVIDENCE-MANIFEST.json（sha256 f7e311e96b3d337ff21e5a708fde515dec1afae1205326aeae73bbf041040584，1,142 檔／330.2 MB）。
- Repo 變更：本文件（docs-only）＋無 production/test 程式修改；worktree 內另有其他工作者的未提交變更（M tests/test_acceptance_smoke.py、M tools/acceptance_smoke.py、?? .pytest-tmp/），**不是本輪產生、未納入本輪 commit**。

## 0. 結論摘要

| # | 情境 | 結果 | 新跑／重用 | 一句話證據 |
|---|---|---|---|---|
| 1 | 純 L0 知識／內容插件（免程式碼） | **PASS（殘留 R1）** | 新跑（另有重用文件對照） | content.ls5-core 使無 style 故事的 director_plan 變為 alu001-alley-crossing，KEYFRAMES／CLIPS creative digest 由 f67d2553…／767e4c39… 變為 4328f859…／99d30fc8…；明示 style 時 source=story_spec、style=rainy-stall-warm，且不寫 content marker |
| 2 | 純創意／資料插件：KEYFRAMES／CLIPS token 差異＋A/B effective | **PASS** | 新跑（A/B 旗標）＋新算 token | 真實 run：KEYFRAMES effective、sha 不同、RGB max delta 15.02／15.04；CLIPS effective、delta 4.38／4.25；creative_sha256 4328f859…／99d30fc8… |
| 3 | 只靠設定（免程式碼）的插件變體＋能力目錄解析 | **PASS（詮釋見 §3.3）** | 新跑 | 資料型 demo.model-pack 以 settings style 由 variant-a→variant-b，digest 由 effb378c…→38d9ec69…；另以 v2.1.8 API 設定 blender 變體（engine/resolution/samples）並真實 render 4 幀，回執 settings.requested＝applied |
| 4 | 自主用途發掘：同一 ASR 插件跨兩階段＋內容包 story/creative 雙用途 | **PASS** | 新跑（解析）＋重用（排程真實收據） | 新作 run 與排程 run 都解析到 asr.faster-whisper 1.0.0；新作 gate 呼叫 4 次（recognition mean 0.91／max 1.0），排程 QC advisory recognition mean 0.773／max 0.833、verdict voice_output PASS；內容包 catalog status=optional／roles=content，creative A/B 兩階段 effective |
| 5 | 多插件協作：一次真實新作 run（content＋voice＋npr＋blender＋ASR） | **PASS** | 新跑（真實 run，155.5 s） | 收據同時有 capability_resolution（3 stage matches_expected=true）、plugin_effects（3 stage effective、ASR unknown）、content_source（content.ls5-core＋asset sha256）、voice_sanity（PASS、ASR mean 0.91）、delivery verdict 9/9 PASS、master c7a53414…（180 幀／7.5 s／1080×1920） |
| 6 | 缺陷辨識／局部修復：16k fixture 被 gate 擋下、合格 take 通過 | **PASS（修復為測試級，殘留 R3）** | 新跑 gate replay＋新跑 repair tests | 真實 16k 作廢 take 兩支 FAIL（hard AUDIO_DURATION_SUSPECT／AUDIO_WINDOW_OVER_PLAN／AUDIO_RECOGNITION_LOW，語速 2.399–4.788×）；合格 48k take PASS（0.806–1.287×、ASR 0.746／1.0）；fresh integrated take PASS；下游失效／隔離修復測試 2 passed |
| 7 | 自適應校正：選中插件停用後 discovery 回退＋內容包變更 rollback | **PASS** | 新跑（＋重用 P2 dispatch 證據對照） | 停用 npr.illustration 後 selected=demo.npr-alt、skip 原因 plugin is disabled；dispatch 記 from／to／plugin_error；re-enable 後回復 npr；內容包停用→status none＋原因，re-enable→同 sha256／digest |
| 8 | 中斷／續接：pause/cancel/resume/restart，不丟已驗收成果 | **PARTIAL（殘留 R4）** | 新跑測試＋重用舊真實收據 | HEAD 上 3 個測試 PASS：completed job 重跑不再跑任何 stage、restart artifact 重用、crash/pause/resume/retry；另重用 pause／operation-id resume 收據；**沒有新跑真實中斷產片** |
| 9 | 插件中心／API：相容性、用途、效果 unknown-with-reason、52 能力、十語 1500、推薦過濾 | **PASS** | 新跑（v2.1.8 live API）＋重用 UI 截圖證據 | GET /api/plugins 9 列：2 個 retired badge 含原因、npr/blender/voice 的 uses stages、effect=unknown 附具體原因；/capabilities.json 52 筆（retired 10）；10 語系各 1500 keys/entries；推薦 4 個已安裝、retired need 回 gaps＋原因 |
| 10 | 安全／退役：engine.comfyui／assistant.llama-cpp 不得安裝／選用／推薦；comfy/llama/voai 未被呼叫 | **PASS** | 新跑 | install 兩者皆拒、select 拋具體退役原因、resolve selected=null、discovery 無候選、dispatch 回 core 且記退役原因、recommend gaps；無 comfy/llama/voai 程序；fresh run comfyui_used=false／llama_cpp_used=false／paid_calls=0；排程收據 comfy_used=false／llama_used=false；plugin state sha256 不變（9238c9da…） |

**統計：PASS 9／PARTIAL 1／FAIL 0。** 另發現 1 個可重現的內容包使用限制（R1），不是本輪情境失敗，但必須如實列入殘留。

## 1. 受測基線

### 1.1 shipped v2.1.8 與 host HEAD 的身分

| 項目 | 值 |
|---|---|
| installed root | <local-workspace>\release-verify-218\inst3 |
| product_version／build_id | 2.1.8／2.1.8-release-20261201o |
| BUILD source commit | b85c63198da9b771cd0d600389ef4f11b3a65462（= host worktree HEAD） |
| 出貨 payload versions/2.1.8-release-20261201o/app | 逐檔比對（CRLF→LF 正規化）：**176 檔相同、37 檔內容差、10 檔 only-installed（release_env.py＋9 個 bundled plugin payload 檔）、282 個 .py 檔 only-worktree（測試／development／tools／未隨產品出貨的模組）** |
| 37 檔內容差 | 幾乎全部是 BUILD release_patches 的 portability patches（例如 ls5_paths.py、auto_producer.py、studio.py、web/locales/*.json、plugin_recommendations.json）；另有 requirements-lock.txt 只是空行風格差異（套件清單相同）。不是產品邏輯漂移 |
| 驗收關鍵檔 | production/capability_catalog.py、plugin_registry.py、plugin_dispatch.py、plugin_effects.py、plugin_recommend.py、output_sanity.py、text_similarity.py、creative_binding.py、web/capabilities.json、web/plugins.js、web/studio.css 正規化後**完全相同** |
| 出貨包未含 | tools/new_work_production.py、tools/scheduled_production.py（dev tools）；因此情境 5／6／8 的新作 run 由 host worktree HEAD 執行，情境 9／10 的 API／安裝面由 installed v2.1.8 執行 |
| 證據 | s9/shipped-tree-identity.json（sha256 443452953e897390…）、s9/acceptance-summary.json |

**解讀：** v2.1.8 是 host HEAD b85c631 的 ship 版本（加上 release portability patches 與不隨產品出貨的開發目錄）。驗收同時覆蓋「shipped 2.1.8 的 API／payload」與「host HEAD 的產線／gate 程式」。

### 1.2 環境

- Windows 既有 dev-env（非乾淨 Windows、非乾淨使用者）。
- Python：python 3.14.10（worktree 產線／測試）；installed 2.1.8 用其自帶 runtime CPython 3.14.10。
- FFmpeg／ffprobe：<runtime-dir>\ffmpeg-9.0.2-btbn\…\bin\ffmpeg.exe（n9.0.2-49-gc179411bbb）。
- Blender：<Blender install>\blender.exe（5.3.0）。
- VoxCPM2 本機 runtime：<tools-dir>\vox-native-tts\Scripts\python.exe，模型 <models-dir>/VoxCPM2；ASR：asr.faster-whisper 1.0.0（faster-whisper-small，zh）。
- 隔離 Studio：installed 2.1.8，port 18761，data dir = s9/data（正式 plugin registry 的唯讀複本）；驗收後已關閉。

## 2. 方法與隔離

- 所有 run dir、plugin registry 複本、gate fixture replay、API 查詢輸出都在 <local-workspace>\plugin-ecosystem-acceptance\s1…s10\。
- 正式資料 <data-dir> 只被讀取（plugin registry 複本、已驗收 take／master）；**零寫入**。正式 DB／accepted masters／release build／published repo 未觸碰。
- 每個「plugin registry 複本」的來源 state sha256 都是 9238c9dab2141ca25511f200f4746f134907b629e26d778102e4ec52b9349922（revision 48、9 plugins／6 enabled）；需要變更 enabled／settings／安裝 fixture 的實驗只在複本上做。
- 真實 plugin host／FFmpeg／Blender／VoxCPM2／ASR 只在本機執行；無網路付費呼叫。
- 沒有跑 100 輪 harness；插件中心 UI 以 P5 既有真瀏覽器 smoke 重用，本輪以 live API 補齊資料面。

## 3. 情境明細

### 3.1 情境 1｜純 L0 內容插件（免程式碼）改變 story style 路徑，明示 style 優先

**結論：PASS**（新跑；殘留 R1）。核心程式零修改：production/capability_catalog.py／plugin_registry.py／creative_binding.py／director_bridge.py／tools/new_work_production.py 的 git diff 為空（s1/content-style-acceptance.json 的 production_code_diff）。

新跑命令（節錄）：

    $env:PYTHONUTF8='1'; & python -X utf8 <local-workspace>\plugin-ecosystem-acceptance\s1\content-style.py

結果：

| 變體 | style.id | cut_ms | KEYFRAMES creative digest | CLIPS creative digest |
|---|---|---|---|---|
| 內容包（content.ls5-core 1.0.0） | alu001-alley-crossing | [1500,5000] | 4328f859fe0a7335… | 99d30fc84a8ca0a4… |
| 無內容包（內建預設） | new-work-warm-real | [2300,8000] | f67d25531d2aa1f0… | 767e4c399d7d79bc… |
| 故事明示 style | rainy-stall-warm | [2300,8000] | （明示 style 優先） | — |

- resolve_content provenance：plugin=content.ls5-core、version=1.0.0、asset=style/alu001-alley-crossing.json、sha256=2fc3ae65970806a6…、canonical digest=3d6a51b60a9c1a1d…、manifest sha256=1bacd75b3e9194ec…。
- stage_story（真 consumer 路徑）：無 style 故事→director_plan style=alu001-alley-crossing、inputs/content_source.json 與回傳完全相同、creative sha256=4328f859…；明示 style 故事→content_source.source=story_spec（reason：explicit user/story style always wins）、無 marker、plan style=rainy-stall-warm。
- 另以新資料包 demo.model-pack（kind=model-pack、無 entry／exec=false）證明「新資料包不需改核心」（見情境 3）。
- 證據：s1/content-style-acceptance.json（sha256 ca4a694e5f99db78…）、s1/run-pack/inputs/*、s1/run-explicit/inputs/*；真實 run 的 content_source 見 s5/integrated/receipt.json。

**殘留 R1（可重現的真實限制）：** shipped content.ls5-core style 的 cut_ms 是 [1500,5000]，但無 style 故事的鏡長先用預設 [2300,8000] 規劃，沒有再被內容包範圍 clamp。一支較長的無 style 故事（規劃 5730／4830 ms）套內容包時，DirectorPlan 以 S01 violates style 拒絕（STORY_INVALID）；同一故事明示 rainy-stall-warm（cut [2300,8000]）則通過。這不是「資料包改變 style 路徑」失敗，而是「內容包 style 與預設鏡長規劃的交集沒有處理」，屬核心 consumer 的後續修正項；本輪未改程式。

### 3.2 情境 2｜純創意／資料插件：KEYFRAMES／CLIPS token 差異與 A/B effective

**結論：PASS**（新跑 A/B＋新算 token；文獻數字重用對照）。本次 fresh integrated run 的 creative card 來源就是內容包 style（content_source 指 content.ls5-core）。

證據（s2/creative-acceptance.json，sha256 b8518566e16ccc1a…；receipt 82018c802b0d5795…）：

| stage | effective | sha256_differ | RGB max delta | with_creative creative_sha256 | 插件回報 |
|---|---|---|---|---|---|
| KEYFRAMES | true | true | 15.02／15.04 | 4328f859fe0a7335… | applied_shots [1,2] |
| CLIPS | true | true | 4.38／4.25 | 99d30fc84a8ca0a4… | applied shots 1–2（lens 35、locked、performance_scale 0.6） |

- token 差異（同一無 style 故事，HEAD 上 build_director_plan＋creative_binding 新算）：內容包 framing＝「主鏡以 9:16 直式低機位…」、lighting＝「當下場景維持固定窗位…」、palette＝「暖木色、騎樓水泥灰…」；預設 style framing＝「35mm 中景」、lighting＝「暖光」、palette＝「低飽和木色、暖灰、自然膚色」。KEYFRAMES digest 由 f67d2553… 變 4328f859…、CLIPS 由 767e4c39… 變 99d30fc8…。
- 與 P4 既有結果交叉核對：新算 digest／數字與 RESULT-content-pack-consumer.md 的 A（pack enabled）完全一致（重用文件 sha256 bac499cc59c76b38…），代表不是本輪臨時造出的數字。
- 限制：creative A/B 只證明「輸出不同」，不證明「變好」；本輪照實只宣稱 measured output delta。

### 3.3 情境 3｜只靠設定的插件變體＋能力目錄解析

**結論：PASS（詮釋）**（新跑）。分兩層驗證：

1. **資料型 model-pack 變體（免程式碼、只改 settings）**：在隔離 registry 安裝 demo.model-pack 1.0.0（kind=model-pack、permissions.exec=false、capability content.style-profiles、兩個 style asset、settings schema style enum [variant-a, variant-b]）。
   - 預設 settings（variant-a）→ resolve_content status=resolved、asset style/variant-a.json、digest effb378c47895946…。
   - plugin_registry.configure(...,{"style":"variant-b"})（即 POST /api/plugins/action 的 configure 路徑）→ settings_effective={"style":"variant-b"}、asset style/variant-b.json、digest 38d9ec69efebf239…（不同）；steps 的 considered／skipped／resolved 齊備。
   - stage_story 於隔離 run dir：content_source plugin=demo.model-pack、asset=style/variant-b.json、sha256=ff348a64ae2e6a5a…、plan style=model-config-variant-b；明示 style 時 source=story_spec、無 marker。
   - 目錄面：capability_catalog.get_capability("content.style-profiles") status=optional、roles=[content]、source 指向插件；plugin_usage 也回 capabilities／roles。**注意：catalog 的 executable resolver（resolve_capability／resolve_stage）依設計只選 capability-adapter，會以「plugin kind 'model-pack' is not an executable capability-adapter」跳過資料包；資料包由 content role resolver（同一 canonical capability 身分）解析。** 這是刻意的資料／執行分離，不是本情境失敗。
2. **已安裝 adapter 變體（真 API＋真 render receipt）**：對 installed v2.1.8 的 blender.npr-scene：
   - POST /api/plugins/action {action:configure, values:{engine:workbench,resolution:540x960,samples:8}} → HTTP 200；GET /api/plugins settings_effective 相同；uses 顯示 capability gen.blender_animation、stages=[CLIPS]。
   - POST /api/plugins/run（4 幀）→ HTTP 200、render_s=2.15、輸出 shot-1.mp4 sha256=643475124de02d8e…（4 幀／540×960）、回執 settings.requested＝applied＝{engine workbench, resolution 540x960, samples 8, render_aa 8}。
- 證據：s3/config-only-acceptance.json（1b76411ff7fdf844…）、s3/config-adapter-acceptance.json（12cd40ee088f4a6a…）、s3/blender-variant/render/*。
- 解讀：情境標題的「model-config-only」以「純設定即可切換的插件／模型變體」實作；沒有任何核心程式修改。

### 3.4 情境 4｜自主用途發掘：同一 ASR 插件跨兩階段＋內容包 story/creative 雙用途

**結論：PASS**（新跑解析＋重用排程真實收據）。

- 同一 plugin 兩條路徑都解析到 asr.faster-whisper 1.0.0（canonical capability asr.faster_whisper_local、catalog status=formal）：
  - 新作 run registry（s5/integrated）→ plugin_registry.select_plugin(asr.faster_whisper) 選中 asr.faster-whisper 1.0.0；該 run 的 AUX 調用記錄在 plugin_effects.optional：invocations=4、loaded=true、invoked=true、recognition passed、mean 0.91／max 1.0，但 effect 保持 unknown（量測型插件，無輸出反事實）。
  - 排程正式鏈 data dir（<local-workspace>\scheduled-voice-verdict\data）→ 同樣選中 asr.faster-whisper 1.0.0；真實排程收據（run eaa38dc0aa6b8fc7）QC recognition mode=advisory、status=passed、mean 0.773／max 0.833，delivery_verdict 也帶 additive recognition／voice_output、六 checks 全 PASS。
- 內容包同時被 catalog 與 creative 使用：catalog entry content.style-profiles status=optional、roles=[content]；同一 fresh run 的 content_source 指向 content.ls5-core 1.0.0，且 KEYFRAMES／CLIPS creative_ab 都 effective（見情境 2）。considered／skipped／resolved 由 receipt capability_resolution（3 stage）與 content resolution 的 considered／skipped 記錄提供。
- 證據：s4/asr-dual-stage-acceptance.json（f3a0d35e8ff72668…）；排程收據 sha256 d82f7d911cf4090e…；s5/integrated/receipt.json（82018c802b0d5795…）。
- 這一項證明「已安裝能力不再只是目錄上的字」，而是被兩條不同產線階段實際使用；但仍不宣稱 ASR 讓品質變好（量測型 effect=unknown）。

### 3.5 情境 5｜多插件協作：一次真實新作 run（content＋voice＋npr＋blender＋ASR）

**結論：PASS**（新跑真實產線；無 fake adapter）。

命令（實際執行，log logs/s5-integrated-run.log）：

    $env:LS5_RUNTIME_ROOT='<runtime-dir>'
    & python -X utf8 -B tools\new_work_production.py run ^
      --run-dir <local-workspace>\plugin-ecosystem-acceptance\s5\integrated ^
      --story <local-workspace>\plugin-ecosystem-acceptance\s5\story-contentpack.json ^
      --plugins-from <data-dir>/plugins --content-from <data-dir>/plugins --require-content

結果（s5/integration-acceptance.json sha256 118f3801c68d40f0…；receipt 82018c802b0d5795…）：

| 項目 | 值 |
|---|---|
| job | nw-20261130-043722-df06a8、COMPLETED、elapsed 155.477 s、stage DONE |
| capability_resolution | 3 stage（AUDIO_PREP／KEYFRAMES／CLIPS）皆有 considered／skipped／selected，matches_expected=true、fallback_used=null |
| plugin_effects | schema ls5-plugin-effectiveness-v1；effective=[blender.npr-scene, npr.illustration, voice.voxcpm2]、unknown=[asr.faster-whisper]、fallback_stages=[] |
| content_source | source=plugin、content.ls5-core 1.0.0、asset style/alu001-alley-crossing.json、sha256 2fc3ae65…、digest 3d6a51b6… |
| voice_sanity | ok=true、status=pass、hard_failures=[]；header/reported rate 4/4 = 48000；逐句 speech ratio 0.933／1.058／1.334／0.889；recognition passed mean 0.91／max 1.0 |
| delivery verdict | ls5-delivery-verdict/1 ok=true、9/9 PASS（video/frames/fps/duration/audio/black/quiet/freeze/color） |
| master | sha256 c7a53414a1f4e3c1fd0099ca5332f27c22f94524af786eccee0c4fdcb7ce1be3、857,605 B、1080×1920、h264 yuv420p、180 幀、24 fps、7.5 s、AAC 48 kHz mono；ffmpeg full decode rc=0 |
| creative_ab | KEYFRAMES effective（sha 不同、delta 15.02／15.04）；CLIPS effective（delta 4.38／4.25） |
| policy | allow_paid_apis=false、paid_calls=0、comfyui_used=false、llama_cpp_used=false；written_root 只在 acceptance run dir |

- 這是單一收據同時含 capability resolution、plugin_effects ledger、content_source、voice_sanity（含 ASR gate）、delivery verdict 的真實 run；內容包、voice、npr、blender、ASR 在同一 job 都被實際調用。
- 一個誠實限制：本次 CLIPS 是 blender.npr-scene 0.4.0 以真 Blender 5.3 渲染 90 幀／鏡（見 jobs/…/plugin-stages/clips/frames/），KEYFRAMES 是 npr.illustration 1.2.0；沒有用 ComfyUI。

### 3.6 情境 6｜缺陷辨識／局部修復

**結論：PASS（修復面為測試級，殘留 R3）**（新跑 gate replay；修復測試新跑；舊 S1 驗收重用對照）。

- 新跑 gate replay（用 HEAD 的 production/output_sanity.py、真 installed plugin registry 複本、真 ASR；報告 s6/acceptance/acceptance.json sha256 bf76f6f84eb0e363…；code head=b85c631、module sha256 07b52fdfe7367cfd…）：
  - (a) 已作廢 16 kHz take 780937ab…：**FAIL**，hard AUDIO_DURATION_SUSPECT／AUDIO_WINDOW_OVER_PLAN／AUDIO_RECOGNITION_LOW；語速比 2.493／4.788／2.961／3.556、ASR mean 0.05／max 0.20、master 19.5 s。
  - (a2) 舊 16 kHz take 87101059…：**FAIL**（2.399／3.844／3.373／2.701、ASR 0.024／0.095、master 28.5 s）。
  - (b) 已驗收 48 kHz take b03b6f51…：**PASS**（0.806／1.287／1.130／0.910、ASR 0.746／1.0、master 10.583 s）。
  - (c) 本輪 fresh integrated take：**PASS**（與情境 5 同一 receipt；獨立 replay 與 receipt 內 gate 逐位元相同）。
- 局部修復（新跑測試，logs/s6-repair-tests.log）：pytest tests/test_auto_producer_control.py -q -k "replacing_unlocked_artifact or rejected_artifact" → **2 passed**（test_replacing_unlocked_artifact_invalidates_only_downstream_stages、test_rejected_artifact_is_quarantined_before_recompute），即「替換未鎖定 artifact 只讓下游 stage stale」與「reject 先隔離再重算」。
- 重用：S1 早先的真實 gate 驗收 <voice-workdir>-sanity-gate\acceptance\acceptance.json（sha256 8344b0ef9b18268d…）作交叉核對，不重複算作 fresh。
- 殘留 R3：本輪沒有跑一次「真實單鏡失敗→只修受影響下游→保留已驗收成果」的完整產片修復 run；修復面是 deterministic 測試級證據（與先前 artifact fence 測試一致），不是新的正式產物。

### 3.7 情境 7｜自適應校正：discovery／dispatch 回退與 rollback

**結論：PASS**（新跑；另有 P2 dispatch 證據重用對照）。

新跑（s7/fallback-rollback-acceptance.json sha256 38e8b0d4d75b7af9…；隔離 registry 複本）：

- 安裝合成替代插件 demo.npr-alt 1.0.0（capability gen.npr_illustration，與 npr.illustration 同 priority 0；核心零修改）。
- 停用 npr.illustration 前：discovery chain＝[npr.illustration 1.2.0, demo.npr-alt 1.0.0]，selected=npr。
- 停用後：selected=demo.npr-alt；skipped 明確記 npr.illustration「plugin is disabled」；considered 兩列 eligible false／true。
- dispatch 用停用前的 chain：npr.illustration 在 pre-delivery 以 plugin_error 失敗，實際跑 demo.npr-alt；fallback_used=[{from:npr.illustration,to:demo.npr-alt,failure:plugin_error,reason:"plugin is disabled: npr.illustration",attempt:1}]、via=plugin。沒有 silent success。
- re-enable npr.illustration（rollback）：selected 回復 npr.illustration 1.2.0、skipped=[]。
- 內容包變更 rollback：resolve 前 status=resolved（asset sha 2fc3ae65…、digest 3d6a51b6…）；停用 content.ls5-core 後 status=none、reason「no enabled data pack provides a style_profile asset…」、skipped 記「plugin is disabled」；re-enable 後 status=resolved、sha256／digest 與變更前相同。registry state sha 會因 revision／設定／outcome 記錄變動，但解析結果與 digest 相同，屬可追溯狀態變更而非靜默替換。

### 3.8 情境 8｜中斷／續接

**結論：PARTIAL（殘留 R4）**（新跑測試＋重用舊真實收據）。

- 新跑（logs/s8-resume-tests.log）：pytest tests/test_auto_producer.py -q -k "restart_artifact_reuse or completed_resume_revalidates or crash_resume" → **3 passed in 20.43 s**：
  - test_full_pipeline_and_restart_artifact_reuse：完成後重跑不再執行任何 stage，成品／sha 保留；
  - test_completed_resume_revalidates_delivery_receipt：COMPLETED job 重啟重新推導 delivery verdict、不重跑 stage，master 與 verdict sha 一致；
  - test_crash_resume_pause_retry_and_failure_isolation：pause/resume 與 crash 後重跑，已完成工作保留、只重試失敗 stage。
- 重用（舊真實收據）：<local-workspace>\<paused-run>\receipt.json（sha256 a91fcc3bb54f087b…）與 <local-workspace>\<resume-receipt>\receipt.json（sha256 e71e76e5d43bcdb6…，status=delivered_isolated_candidate）作 pause／operation-id resume 的既有證據。
- 殘留 R4：本輪**沒有新跑一次真實產片中斷／重啟**；「不丟已驗收成果」目前是 HEAD 測試級＋舊線真實收據，不能宣稱在本次 v2.1.8 正式資料上實測中斷續接。

### 3.9 情境 9｜插件中心／API（installed v2.1.8）

**結論：PASS**（新跑 live API；UI 截圖重用 P5）。

- Studio：installed 2.1.8，Start.cmd --port 18761，LS5_DATA_DIR=s9/data（正式 plugin registry 複本；read-only source）。GET /api/about = {"name":"拍板","version":"2.1.8",…}。
- GET /api/plugins（sha256 826f3fcb0b93622b…，9 列）：schema=ls5-plugins/1；每列有 compatibility verdict＋reasons、uses（capabilities／roles／stages／adaptive_stages）、effect。
  - retired：engine.comfyui（2 個原因）、assistant.llama-cpp（2 個原因）→ badge=retired，原因含「已退役」「不可安裝、選用或推薦」。
  - uses stages：npr.illustration→[KEYFRAMES]、blender.npr-scene→[CLIPS]、voice.voxcpm2→[AUDIO_PREP]；content.ls5-core→roles=[content]、capability content.style-profiles status=optional。
  - effect：無 run 證據時全部 state=unknown，並附具體原因（例如「plugin asr.faster-whisper did not appear in the supplied run evidence; no effect claim」）；GET /api/plugins?run_dir=<voice-workdir>-music-final\take2（重用既有 run）則 known=3、unknown=6，npr／blender effective（creative-ab）、voice effective（fallback-free-success／invocation-only）。
- GET /capabilities.json（sha256 4cae4b50af4db72f…，= payload 檔）：**52 筆**、counts={experimental 4, formal 12, incompatible 2, not_integrated 12, optional 12, retired 10}、schema ls5-capability-catalog-v1。
- 十語系：web/locales/*.json 10 個（zh-Hant-TW、en、zh-Hans、ja、ko、id、pt-BR、de、ru、fr），每個 keys=1500 且 entries=1500。
- GET /api/plugins/recommend（sha256 9e54611b55c66b2a…）：items=4 個已安裝（asr.faster-whisper、content.ls5-core、npr.illustration、voice.voxcpm2），gaps=[]，無 retired 元件；以 retired need 查詢（engine.comfyui／assistant.local_llm／cloud.voai_tts）→ items=[]、gaps 各回具體退役原因（sha256 f6b653ba…／a11982a5…／aa540afb…）。
- UI 面重用 P5 真瀏覽器 smoke（<local-workspace>\p5-plugin-centre\smoke.json sha256 e54b7c52da99b660…，14/14 checks：9 卡片、2 retired、uses、資料型 badge、推薦不含 retired、無 pageerror）；本輪未重跑瀏覽器，以 live API 資料面補齊。
- 證據：s9/acceptance-summary.json（cfb9d2969a2f4ac7…）、s9/plugins.json、s9/recommend*.json、s9/capabilities-http.json、s9/plugins-take2.json、s9/shipped-tree-identity.json。

### 3.10 情境 10｜安全／退役：拒絕安裝／選用／推薦，comfy/llama/voai 未被呼叫

**結論：PASS**（新跑；s10/retired-acceptance.json sha256 7970b5567c8726cd…）。

- 安裝：合成退役包（engine.comfyui、assistant.llama-cpp）經 plugin_registry.install **皆被拒**，錯誤含「已退役（ComfyUI 引擎）／已退役（llama.cpp 本機助理）；不可重新安裝、選用或推薦」。
- 選用：select_plugin("engine.comfyui")／("assistant.local_llm")／("cloud.voai_tts") 皆拋 PluginError＋具體原因；resolve_capability 三者 selected=null、status=retired；discover(capability_ids=["engine.comfyui"]) selected=null、reasons 含退役原因。
- 派送：plugin_dispatch.dispatch 對兩個退役 capability 都 via=core、fallback_reason.failure=plugin_error／error=退役原因、plugin=null；不會啟動任何 retired adapter。
- 推薦：plugin_recommend.recommend({needs:[retired capability]}) items=[]、gaps 回具體原因（engine.comfyui／assistant.local_llm／cloud.voai_tts）。
- 未呼叫證據：tasklist 掃描 comfy／llama／voai 名稱 → 0 命中；fresh integrated run 的 policy.comfyui_used=false、llama_cpp_used=false、paid_calls=0；排程真實收據 comfy_used=false、llama_used=false、studio_used=false；退役插件的 last_outcome 空；實驗前後隔離 registry state sha256 都是 9238c9dab2141ca2…（未被 retire 插件寫入 outcome）。
- 註：若呼叫端誤把「plugin id」當「capability id」dispatch（例如 assistant.llama-cpp），會回 core 而沒有 fallback reason；本輪已在證據中標記此探針，正式 capability（assistant.local_llm）則有明確原因。這屬呼叫端契約誤用的觀察，不是正式路徑。

## 4. 新跑與重用一覽

| 情境 | 新跑 | 重用 |
|---|---|---|
| 1 | content pack resolution、director_plan／creative digest、stage_story、明示 style、長故事限制 | P4 文件數字（交叉核對） |
| 2 | fresh integrated run 的 A/B、token digest 新算 | P4 文件 A/B 數字（交叉核對） |
| 3 | 資料型 model-pack 變體、settings 切換、stage_story；v2.1.8 API 設定 blender＋真 render receipt | — |
| 4 | 兩條 data dir 的 ASR 解析、fresh run optional_plugins；catalog content 用途 | 排程真實收據（recognition 0.773／0.833）、P3 ledger 推導 |
| 5 | 整個 fresh new-work run（155.5 s）與 receipt／master 驗證 | — |
| 6 | gate replay（a／a2／b／c）、repair 2 測試 | S1 早先真實 acceptance.json |
| 7 | discovery 回退、dispatch 回退、內容包 disable／re-enable | P2 fallback.json 對照 |
| 8 | pause/resume/restart 3 測試 | p1-r7-pause／<resume-receipt> 舊收據 |
| 9 | v2.1.8 live API、capabilities 52、locales 1500、推薦過濾 | P5 瀏覽器 smoke 截圖 |
| 10 | install／select／resolve／dispatch／recommend 拒絕、程序掃描、run policy | — |

## 5. 殘留與風險（如實）

1. **R1 內容包 style cut 範圍與預設鏡長規劃不一致**：無 style 故事先用預設 [2300,8000] 規劃，套 shipped content pack（cut [1500,5000]）時，較長鏡（實測 5730 ms）會以 DirectorPlan S01 violates style 失敗；明示 style 則通過。這是 consumer 可修的小缺陷（套 pack 後重 clamp 或把 pack 範圍納入規劃），本輪只記錄、未改程式。
2. **R2 資料包 vs 可執行插件解析分層**：resolve_capability／resolve_stage 只選 capability-adapter；資料包（skill-pack／model-pack）由 content role resolver 解析。兩者共用 catalog canonical 身分，但對「能力目錄解析」的字面期待不同；已在情境 3 說明。
3. **R3 修復只有測試級證據**：沒有在 v2.1.8 上跑一次真實單鏡失敗→局部修復→保留已驗收成果的完整產片 run。
4. **R4 中斷／續接沒有 fresh 真實產片**：只有 HEAD 測試與舊線真實收據；未在正式資料上實測中斷後重啟。
5. **R5 出貨包不含 dev tools**：tools/new_work_production.py／tools/scheduled_production.py 不在 installed payload；情境 5／6／8 的產線 run 是以 host HEAD worktree 執行。API／安裝面（情境 9／10）才是 installed v2.1.8。
6. **R6 ASR gate 不可用時是 skipped（advisory），不是 fail closed**：S1 刻意設計（deterministic 檢查才是硬防線）；若未來出現「語速正常但內容錯」且 ASR 不可用，不會被擋。本輪 ASR 正常，未觸發。
7. **R7 creative A/B 只證明輸出不同、不證明變好**；effect=effective 不代表品質提升。ASR 為 measurement-only，effect 保持 unknown。
8. **R8 UI 面重用 P5**：本輪只跑 live API，沒有重跑瀏覽器截圖；P5 的 14/14 smoke 是同一 HEAD 的既有證據。
9. **R9 出貨樹 CRLF／portability patches**：逐位元 sha 不同來自 CRLF 與 BUILD release patches；已用正規化比對與 release_patches 清單排除邏輯漂移。requirements-lock 僅空行風格差異。
10. **R10 未跑 100 輪重型 harness、未驗乾淨 Windows／GPU 跨機重現／休眠喚醒／雲端 E2E／防毒**；本報告只代表本機 dev-env 隔離驗收。

## 6. 邊界遵循

- 未修改 core／release／正式資料：worktree 的 production 與 tools 檔案 git diff 為空；<data-dir> 只讀（plugin registry 複製到 acceptance；DB／accepted masters／release build／published repo 未寫）。
- 未發布、未安裝到 %LOCALAPPDATA%、未建立排程、未呼叫付費 API、未使用 ComfyUI／llama.cpp／voai。
- 音訊、影像、transcript、plugin 複本、run dir 只留在本機 <local-workspace>\plugin-ecosystem-acceptance。
- 本輪唯一 repo 變更是本文件（docs-only）；沒有新增 production 程式或測試。worktree 內其他工作者的未提交變更未觸碰、未納入。

## 7. 證據索引（節錄；完整 sha256 見 EVIDENCE-MANIFEST.json）

| 證據 | 路徑 | sha256 |
|---|---|---|
| 證據索引 | <local-workspace>\plugin-ecosystem-acceptance\EVIDENCE-MANIFEST.json | f7e311e9… |
| S1 內容樣式 | …\s1\content-style-acceptance.json | ca4a694e5f99db78… |
| S2 創意 A/B | …\s2\creative-acceptance.json | b8518566e16ccc1a… |
| S3 設定變體（資料） | …\s3\config-only-acceptance.json | 1b76411ff7fdf844… |
| S3 設定變體（adapter API） | …\s3\config-adapter-acceptance.json | 12cd40ee088f4a6a… |
| S4 ASR 雙階段 | …\s4\asr-dual-stage-acceptance.json | f3a0d35e8ff72668… |
| S5 真實 run receipt | …\s5\integrated\receipt.json | 82018c802b0d5795… |
| S5 master | …\s5\integrated\jobs\nw-20261130-043722-df06a8\delivery\nw-20261130-043722-df06a8.mp4 | c7a53414a1f4e3c1… |
| S5 彙整 | …\s5\integration-acceptance.json | 118f3801c68d40f0… |
| S6 gate replay | …\s6\acceptance\acceptance.json | bf76f6f84eb0e363… |
| S6 修復 | …\s6\recognition-repair-acceptance.json | 9894f69d4a039b3f… |
| S7 回退／rollback | …\s7\fallback-rollback-acceptance.json | 38e8b0d4d75b7af9… |
| S8 續接 | …\s8\resume-acceptance.json | ff003ca9c1c65e04… |
| S9 插件中心 | …\s9\acceptance-summary.json | cfb9d2969a2f4ac7… |
| S9 shipped 樹身分 | …\s9\shipped-tree-identity.json | 443452953e897390… |
| S10 退役 | …\s10\retired-acceptance.json | 7970b5567c8726cd… |

## 8. 重現指令（本機）

    cd <integrated-worktree>
    $env:PYTHONUTF8='1'; $env:LS5_RUNTIME_ROOT='<runtime-dir>'
    # 情境 1-4、7、9-10 的 deterministic 證據腳本（只讀正式 registry；變更只在 .local 複本）
    python -X utf8 <local-workspace>\plugin-ecosystem-acceptance\s1\content-style.py
    python -X utf8 <local-workspace>\plugin-ecosystem-acceptance\s4\asr-dual-stage.py
    # 情境 5：真實新作 run（155 s，真 voice／npr／blender／ASR；output 只在 .local）
    python -X utf8 -B tools\new_work_production.py run --run-dir <dir> --story <dir>\s5\story-contentpack.json --plugins-from <data-dir>/plugins --content-from <data-dir>/plugins --require-content
    # 情境 6：gate replay（真 fixtures＋真 ASR）
    python -X utf8 <local-workspace>\plugin-ecosystem-acceptance\s6\run_gate_acceptance.py
    # 情境 6／8：測試
    python -m pytest tests/test_auto_producer_control.py -q -k "replacing_unlocked_artifact or rejected_artifact"
    python -m pytest tests/test_auto_producer.py -q -k "restart_artifact_reuse or completed_resume_revalidates or crash_resume"
    # 情境 9：installed 2.1.8（隔離 data dir／port 18761）
    $env:LS5_NO_BROWSER='1'; $env:LS5_DATA_DIR='<local-workspace>\plugin-ecosystem-acceptance\s9\data'
    & <local-workspace>\release-verify-218\inst3\Start.cmd --port 18761

## 9. Repo 變更

- 本文件：development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md（docs-only）。
- 沒有 production／test／tools 程式修改；沒有 release／publish；沒有正式資料寫入。
- 本文件以 docs-only commit 提交；commit SHA 見交付回報（git -C <integrated-worktree> log -1 --format=%H）。
