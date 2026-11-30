# Changelog / 變更紀錄

## 2.4.1 — 2026-12-01（director-locked timeline；來源 commit 860cb21）

Patch release. Build 2.4.1-release-20261201v; ZIP SHA-256 f5d1b31b685c42031903d8937d1a820a43a6a240d212c7497496e0f5d054937f; 114,586,312 bytes.

### Fixed

- Retired the max(plan, dialogue-window) shot extension. The director plan is the hard timeline; the deterministic core fails closed with AUDIO_WINDOW_OVER_PLAN instead of extending a shot to follow the measured WAV.
- Director planning estimate is separated from the calibrated voice gate rate so planning can reserve enough time without failing voice duration sanity.
- Formal deepseek-flash take: director-locked 109/95/102 frames, dialogue 90/90/90 frames; no shot was extended.
- Master 4420ed1425fe28f271c7765fc974081624c7b8ff3f4d81c1fd5d0302f108ed4c; 9/9 delivery PASS; voice pass.
- P0 timeline test run: job nw-20261130-110324-38a421; operation bd2d6357-abfe-47a7-aa38-ab1c48e9fb50; usage 411/352.

### Still open

- Studio services UI does not yet expose the DeepSeek row/assist option.
- VoxCPM2 mainline llama.cpp native TTS acceptance not yet performed.
- Plugin migration work order has not yet been fully audited; no architecture claim is made in this patch.


## 2.4.0 — 2026-12-01（DeepSeek provider formal integration；來源 commit 860cb21）

Minor release. Build 2.4.0-release-20261201u; ZIP SHA-256 19695045f96490101f10e4fac1213f2122f702b20437e201a5877fea8c6311e2; 114,586,092 bytes.

### Added

- DeepSeek OpenAI-compatible provider in shot_assist, new-work production and the Windows scheduled entry, using a key stored only in Windows Credential Manager (Clapperboard/DeepSeek/APIKey).
- DeepSeek is available to the AI-director provider route; Bonsai 2.5 27B PTQ1_0 MTP and Qwen3.5-4B remain available.
- Minimal real call verified: deepseek-flash, non-thinking (reasoning_effort none), usage 9/1, response 43b92286-be35-4326-9a70-2be80968efb6.

### Verification

- Formal packaged entry: tools/Scheduled-Production.cmd --new-work-provider deepseek --shots 3.
- Job nw-20261130-104752-425e4b COMPLETED; operation c4705232-e56d-4fb4-a7cf-6165174b5ba9; model deepseek-flash; usage 411/392; response 57f416b3-4a76-411e-a51c-144ec39a930a.
- Master a397b20b6fc38d551017de9e20e4fcd0dcbaccde6dff424516b47181baa53074; 11.25s/270f/1080x1920; verdict 9/9 PASS; voice pass.
- Build gates and privacy scan PASS.

### Known limitation

- The formal sample still used the previous max(plan, dialogue-window) timeline: planned 56/69/69 frames, delivered 90/90/90. Director-locked, voice-adapts-to-picture timeline is not yet enforced; this remains a P0 defect.
- Studio services dialog does not yet expose a DeepSeek row; the secure credential window and provider/CLI/scheduled route are operational.


## 2.3.0 — 2026-12-01（packaged formal local-entry chain；來源 commit 860cb21）

Minor release. Build 2.3.0-release-20261201t; ZIP SHA-256 3bf68e2831233e7e1bc8ed85f0e485e6af38357ba45a70ac7c49b67e24952f25; 114,584,481 bytes.

### Fixed

- The packaged scheduled entry tools/Scheduled-Production.cmd now resolves the bundled runtime and install-root data instead of developer paths.
- scheduled_production properly resolves the installed data/plugins registry for local-llama-cpp, so the packaged chain reaches the provider route.
- Package includes the scheduled/daily/new-work/series_state tools and their director-bridge dependencies; local provider route no longer dies on missing modules.
- Bonsai 27B CPU profile remains available when GPU admission cannot meet its VRAM requirement; Qwen3.5-4B remains fallback.

### Verification

- Packaged entry command: tools/Scheduled-Production.cmd --data-dir <installed-or-isolated-data> --new-work-provider local-llama-cpp --shots 3.
- Operation 3d324080-fe17-41b6-9aec-adec24c3a993; model bonsai-2.5-27b-ptq1_0-mtp-cpu; usage 438/499; response chatcmpl-Iy5hW6ZIem3u4GdBrjazhD8inybjVXNM.
- Job nw-20261130-090228-7274c6 COMPLETED; master 9c899ebe7e8dd3ef05b630a107074263af9ae562c4478e2d0f589d4ad930a256.
- 11.25s/270f/1080x1920; verdict 9/9 PASS; voice_sanity pass; shot plan 56/56/56 -> 90/90/90 frames.
- Build gates: all PASS; privacy scan 0; ZIP/MANIFEST integrity PASS.
- Prior releases and 《深夜咖啡殘音》 9b64841a... / 9/9 receipt remain valid; no re-acceptance.


## 2.2.2 — 2026-12-01（Bonsai 27B formal local production；來源 commit 860cb21）

Patch release. Build 2.2.2-release-20261201s; ZIP SHA-256 111635fdc84837b6911a7ecc004a36c2fbf8ecedcd39174431bc7c600a209fcd.

### Added / Fixed

- Bonsai 2.5 27B PTQ1_0 MTP is the primary local creative model. When GPU admission cannot satisfy its 8500 MiB requirement, the provider uses a same-model CPU inference profile instead of silently switching to a different model; Qwen3.5-4B remains the compatible fallback if Bonsai cannot run.
- CPU profile uses the same verified Bonsai GGUF/runtime/security scan, loopback-only server and on-demand unload; no model weights or runtime are bundled.
- Voice/shot timeline adaptation remains active; the verified take extended planned 69/56/39 frames to 90/90/90 frames from the measured dialogue window.

### Verification

- Formal scheduled entry: tools/scheduled_production.py --new-work-provider local-llama-cpp --shots 3.
- Model operation 6fe62f85-8273-46ff-9eed-2a05b1dac1f3; model bonsai-2.5-27b-ptq1_0-mtp-cpu; usage 441/441; response chatcmpl-8GPmL8MnpK4VmnzXzpGyQB7w44FhOSHq.
- Job nw-20261130-084439-6b02b3 COMPLETED; master b59c65cd6ce6d0c6c26d6cacc58340f5c5f33b0330eefba38c04f1c66723110f; 11.25s/270f/1080x1920; delivery verdict 9/9 PASS; voice_sanity pass.
- Build gates: i18n/docs/client/extract/placeholder, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy 0, MANIFEST/ZIP — PASS.
- 2.2.0/2.2.1 releases and 《深夜咖啡殘音》 master 9b64841a... / 9/9 receipt remain valid; no re-acceptance.


## 2.2.1 — 2026-12-01（Bonsai primary, Qwen fallback；來源 commit 860cb21）

Patch release. Build 2.2.1-release-20261201r; ZIP SHA-256 ddd0587248a3df6b05b392ffd4c69a21833c2b10ae7210f4a8ba2a4de7f39f81, 114,448,223 bytes, 2111 members.

### Changed

- Local creative provider profile order: Ternary Bonsai 2.5 27B PTQ1_0 MTP is the primary local model; Qwen3.5-4B remains the compatible fallback. Selection still goes through host admission and on-demand load/unload.
- Qwen fallback VRAM admission declaration calibrated to 3400 MiB (measured peak about 3.6 GiB on this host); Bonsai remains declared at 8500 MiB and is skipped when the GPU cannot satisfy it.

### Verification

- Formal scheduled entry: tools/scheduled_production.py --new-work-provider local-llama-cpp --shots 3.
- Model call operation 95df62c0-1381-4c23-a50d-61ecaee99531; model qwen3.5-4b-q4-k-m (Bonsai primary attempted, fallback selected because free VRAM < Bonsai admission); usage 441/445 tokens; response chatcmpl-M17et3Y9pX77M52KhJXR8pDyeqrZaNZQ.
- Job nw-20261130-083613-f0989e COMPLETED; master f097bfec64db0c748c8c32a929faa53679e50761e6992f779439c0503347c077; 11.25s/270f/1080x1920 h264 bt709 aac48k mono; delivery verdict 9/9 PASS; voice_sanity pass.
- Timeline: planned 39/43/39 frames -> 90/90/90 frames (dialogue-window); no voice speed-up or truncation.
- Build gates unchanged and PASS: i18n/docs/client/extract/placeholder, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy 0, MANIFEST/ZIP.
- Preserved previously accepted 2.2.0 release and 《深夜咖啡殘音》 9/9 master 9b64841a...; no re-acceptance of proven capabilities.


## 2.2.0 — 2026-12-01（local creation & voice timeline；來源 commit 860cb21）

Minor feature release. Build 2.2.0-release-20261201q; ZIP SHA-256 4949cf52e89d2401095515ef371df59ae0aa90b399f7955971705a13d3094809, 114,448,223 bytes, 2111 members.

### Added

- local-llama-cpp creative provider: host-admitted local llama.cpp inference for Studio writing assistance and scheduled new-work, with Qwen3.5-4B / Ternary Bonsai 2.5 27B model profiles, loopback-only transport, on-demand load/unload and GPU/VRAM preflight. Model weights and external llama.cpp runtime are user-supplied, never bundled.
- Voice/shot timeline adaptation: the core retimes each shot from the measured dialogue window (compute_retimed_shot_frames) instead of speeding or truncating voice; output-sanity hard bands widened to accept expressive TTS up to 2.2x while still rejecting the 16 kHz mislabel and 3x-slow regressions; ASR recognition stays a gate.
- voice.voxcpm2 1.1.1 source-only plugin is now bundled: installer bootstraps it under data/plugins; VoxCPM2 model/runtime remain external (LS5_VOX_PYTHON, LS5_VOX_MODEL).
- Capability catalog restores the optional llama.cpp local model/assistant identities; ComfyUI/voai remain retired; optional engine/Blender paths stay optional and non-blocking.

### Fixed / Changed

- Public capability catalog (web/capabilities.json) regenerated from the shipped catalog; 52 entries, 8 retired identities, 12 formal.
- l10n catalogs regenerated with the new assist-provider strings; all ten locales pass extract/check/client/docs gates.
- Release builder accepts the 2.2.0 source tree, bundled voice plugin, and updated catalog gate; privacy scan 0 hits.

### Verification

- Build gates: i18n/docs/client/extract/placeholder, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy marker 0, ZIP integrity — PASS.
- Formal scheduled local master nw-20261130-081123-8dd327: master 81fbdd9058d3f78841479f48c413f29b1fe1fb06284f4736217e2d9137a23d67 (7.5s/180f/1080x1920, delivery verdict 9/9 PASS, voice_sanity pass); plan 48/43 frames retimed to 90/90 (dialogue-window), no speed-up/truncation.
- Clean Windows install remains planned/non-blocking; see RELEASE-NOTES-2.2.0.md.


本檔記錄公開發行與公開原始碼的變更。發行包的建置證據另見 RELEASE-EVIDENCE.md 與 GitHub Release notes。

## 2.1.9 — 2026-12-01（final convergence release；來源 commit f11d62a）

Patch release on the 2.1.x line. Candidate p: 2.1.9-release-20261201p，ZIP SHA-256 39979ca65864d271e25c79df67ade53375559e2f5b8f4e876513d9265b461068、114,437,212 bytes、2106 members、payload 224 files（215 selected 含 production/plugin_resources.py + npr.illustration 1.2.0 + blender.npr-scene 0.4.0）。

### Added / Fixed

- G3：scheduled auto-resume 與 stale PID lock 回收；Studio-closed kill→resume 母帶與未中斷參考 bit-identical。
- G5/R3：real per-shot local repair（單一 invalid artifact 不再中止整輪）。
- G13：measured resource contracts、plugin preflight、formal manifest refresh、host admission entry。
- Manifest output contract 強制與測試；plugin authoring 支援 data-only creative pack 與 model-config provider variants；plugins-work 新增 source-only 範例。
- G4/G11 operational reconciliation 與 evidence docs。
- 保留 MAXIMUM CORE INTELLIGENCE 能力（capability catalog 52/10、plugin centre/effectiveness、L0/L1 content packs、voice sanity gate 48k、scheduled audio contract、recovery/migration/music）。

### Acceptance matrix

- A/C/E PASS；D engineering PASS 但 autonomous new work 受 G1/B 阻擋；B BLOCKED（無已整合且驗證的本機創作 runtime，也無已授權 provider）。
- Stop-condition receipt：停止非必要開發、保留 blocker 收據、不新增功能延長開發（development/CONVERGENCE-BLOCKER-RECEIPT.md）。

### HOLD（不變；不得宣稱 crash-safe／power-loss-safe）

- Windows power-loss/directory ordering 未證；external writers；direct payload/old update.cmd bypass（Migrate documented）；fresh Install.ps1 在 journal 外；synthetic/stub tests。

### Voice/master notes（保留）

- voice plugin 1.1.1 source-only、未 bundle；舊 1.0.0/1.1.0 masters 16k label 無效（11 保留）；有效母帶 b03b6f51...（10.583s PASS 9/9）。

### Verification

- convergence smoke 91/91（含 Studio-closed kill→resume bit-identical）；About 2.1.9；both bundled plugins；receipts。
- candidate e/f/g/h、2.1.2(i)至 2.1.8(o) 均不得發布；僅 candidate p 可發布。

## 2.1.8 後續 source/docs 更新 — 2026-11-30（來源 commit 175e8b7）

發行二進位不變（仍為 2.1.8-release-20261201o，ZIP SHA-256 3467ad76...）；R1 修正只在 dev tool，不在 shipped payload。本節記錄：

- 2.1.8 candidate o 驗收：100/100 dev-env Studio 輪次，0 產品與 harness 缺陷；About 2.1.8、both bundled plugins、capabilities 52、十語 1500 keys、privacy-marker 0。
- Plugin ecosystem 驗收：9 PASS / 1 PARTIAL / 0 FAIL；real multi-plugin run 母帶 c7a53414...；16k gate FAIL、48k gate PASS；retired entries 被拒；plugin centre 證據通過。
- R1 dev-tool 修正：content-pack cut_ms 套用到 style-less 長故事；explicit style 與 no-pack 維持 byte-identical。僅 tools/new_work_production.py（dev tool），非 shipped app code；2.1.8 ZIP 不變。
- 新文件：development/ACCEPTANCE-100-v218.md、development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md、development/RESULT-content-pack-clamp.md。

## 2.1.8 — 2026-12-01（release；來源 commit b85c631）

Patch release on the 2.1.x line. Candidate o: 2.1.8-release-20261201o，ZIP SHA-256 3467ad76e1c7df9c30db0ea413f51ec1a6b01da580c645c125aaaaa1bda6654b、114,425,622 bytes、2105 members、payload 223 files（214 selected + npr.illustration 1.2.0 + blender.npr-scene 0.4.0）。

### Added

- MAXIMUM CORE INTELLIGENCE 首發：capability catalog + retired gate（52 entries、10 retired；comfy/llama/voai 清理）、deterministic discovery/fallback、plugin effectiveness ledger、plugin-centre evidence UI（十語 1500 keys）、L0/L1 content-pack loader + content.ls5-core style consumer、voice output sanity gate（48k 契約／ASR；16k takes fail）、scheduled audio contract + advisory recognition。
- 保留 restartable plugin recovery、journal/recover v3、update metadata fixes、Migrate.cmd、optional deterministic music-bed。

### HOLD（不變；不得宣稱 crash-safe／power-loss-safe）

- Plugin-temp kill 已修 tested boundaries；Windows power-loss/directory ordering 未證。
- External writers；direct payload/old update.cmd bypass（Migrate documented）；fresh Install.ps1 在 journal 外；synthetic/stub tests。

### Voice/master notes

- voice plugin 1.1.1 source-only、未 bundle；48k 契約修正。
- 舊 1.0.0/1.1.0 new-work masters 16k label 無效（11 個保留、未刪除）；有效母帶 b03b6f51...（10.583s，PASS 9/9）。
- local ASR 無法轉錄 voice.voxcpm2 輸出（Microsoft TTS 可），另案調查。

### Verification

- capability gate + install/update/rollback smoke 86/86；About 2.1.8；both bundled plugins；receipts。
- candidate e/f/g/h、2.1.2(i)至 2.1.7(n) 均不得發布；僅 candidate o 可發布。

## 2.1.7 後續 source/docs 更新 — 2026-11-30（來源 commit ced16b4）

發行二進位不變（仍為 2.1.7-release-20261201n，ZIP SHA-256 3ef35a9b...）；ZIP 不含 voice plugin。本節記錄 docs-only 更新：

- voice plugin 1.1.1（source-only）sample-rate 修正：寫入模型輸出 48 kHz，而非 16 kHz label。
- 以 voice 1.0.0/1.1.0 產生的舊 new-work masters 因 16 kHz label 對交付無效；11 個舊母帶保留、未刪除。
- 新的有效母帶 b03b6f51...：10.583 s，PASS 9/9。
- 整合新的最高工作單 development/MAXIMUM-CORE-INTELLIGENCE.md；新增 PLUGIN-ECOSYSTEM-RECONCILIATION.md、CORE-AUTONOMY-RECONCILIATION.md、VOICE-MUSIC-FINAL.md、RESULT-final-master.md 與 tests/test_voice_rate_fix.py。
- 未改 app payload、binary、排程或 release；voice plugin 仍為 source-only、未 bundled。

## 2.1.7 — 2026-12-01（patch release；來源 commit 7cc7a36）

Patch release on the 2.1.x line. Candidate n: 2.1.7-release-20261201n，ZIP SHA-256 3ef35a9b434dedd0d91d9d124d3d4acdeb2867709674d9dc5e5d95e7204917b4、114,368,135 bytes、2101 members、payload 219 files（210 selected 含 production/series_music.py + npr.illustration 1.2.0 + blender.npr-scene 0.4.0）。

### Added

- Migrate.cmd：一次性 control-plane migration，供 shipped 2.1.3/2.1.4/2.1.5 安裝使用；journaled、Studio gate、--resume / --rollback-migration、migration receipt。real smoke 2.1.3→2.1.7 rc0、rollback-migration 還原、data intact。
- production/series_music.py：optional deterministic music-bed mix（series theme）；37 秒 theme asset **NOT shipped**（local-only），mix 為 opt-in。
- restartable plugin recovery、v3 journal/recover、update metadata 修正保留。

### HOLD（不得宣稱 crash-safe / power-loss-safe）

- plugin temp kill 已在 tested boundaries 修正，但 Windows power-loss/directory ordering 未證。
- External writers 未處理；direct payload edits 與舊 update.cmd 可繞過新 control plane（Migrate.cmd 為 documented 路徑）。
- Fresh Install.ps1 在 lifecycle journal 外。
- Recovery/migration 由 synthetic tests + stub runtime 覆蓋，不是完整真實機器 crash 測試。

### Voice/ASR note

- Local ASR 無法轉錄 voice.voxcpm2 輸出，但可轉錄 approved Microsoft TTS；另案調查，未宣稱解決。voice 1.1.0 source-only、**未 bundle**；music bed 未降低 dialogue。

### Verification

- install/update/rollback + real migration smoke 84/84；toolchain 66/66；About 2.1.7；both bundled plugins；receipts。
- candidate e/f/g/h、2.1.2(i)、2.1.3(j)、2.1.4(k)、2.1.5(l)、2.1.6(m) 均不得發布；僅 candidate n 可發布。

## 2.1.6 — 2026-12-01（patch release；來源 commit f4fa241（binary）／c99518b（docs））

Patch release on the 2.1.x line. Candidate m: 2.1.6-release-20261201m，ZIP SHA-256 db33f49cc89cb5a9b83ebb60136e560ff5550bb1512ff5af6a3212290144592e、114,353,992 bytes、2099 members、payload 218 files（209 selected + npr.illustration 1.2.0 + blender.npr-scene 0.4.0）。

### Added

- Restartable plugin recovery：plugin staging temp 移到 live tree 外、plugin ops journaled、recovery 可重啟；live plugin temp write 期間 kill 在已測邊界可恢復。v3 journal/recover；update metadata 修正保留。
- Voice 1.1.0 formal acceptance（source-only、**未 bundle**）：formal data rev 47、兩次同規格 formal take 的 TTS 4/4 相同、shot plan 378f/306f → 684f/28.5s 相同、both verdict PASS；video bytes 不同（不宣稱相同）。

### HOLD（不得宣稱 crash-safe／power-loss-safe）

- Windows power-loss 行為與 filesystem directory ordering 未證。
- Uncooperative external writers 未處理。
- 2.1.3 → 2.1.6 仍須以舊 installed updater 完成那一跳。
- Fresh Install.ps1 在 lifecycle journal 之外。
- recovery 由 synthetic tests + stub runtime 覆蓋，不是完整真實機器 crash 測試。

### Verification

- install/update/rollback smoke 67/67；About 2.1.6；both bundled plugins；receipts。
- candidate e/f/g/h、2.1.2(i)、2.1.3(j)、2.1.4(k)、2.1.5(l) 均不得發布；僅 candidate m 可發布。

## 2.1.5 — 2026-12-01（patch release；來源 commit f2e39fd）

Patch release on the 2.1.x line. Candidate l: 2.1.5-release-20261201l，ZIP SHA-256 0eb0c1a5dc53f42ce70d2fa0e5d6364339b0a2851a30365872a60750b7ac09ae、114,352,356 bytes、2099 members、payload 218 files、i18n 1477 keys。

### Added

- Guarded update/rollback recovery：persistent lifecycle journal、recover 流程、kernel file lock、plugin lifecycle mutation plan、orphan cleanup、legacy normalization。
- VoxCPM2 1.1.0 per-line TTS determinism（host tooling：staging + runner seeds）。**voice plugin 未 bundled**；發行包 bundled plugins 仍只有 npr.illustration 1.2.0 與 blender.npr-scene 0.4.0。
- 2.1.4 的 R1–R4 metadata/manifest/rollback 修正保留。

### HOLD（不得宣稱 crash-safe）

- update/rollback 不是 crash-safe 或 power-loss-safe；recovery 是 guarded，不是跨停電的 transaction。
- 在 live plugin temp write 期間 kill，下一次啟動可能需要手工衝突處理。
- 2.1.3 → 2.1.5 仍需以舊 updater 完成那一跳。
- 外部 writer 或直接改 payload 會繞過 installer，不會被偵測／恢復。
- recovery 由 synthetic tests + stub runtime 覆蓋，不是完整真實機器 crash 測試。

### Verification

- install/update/rollback smoke 67/67；toolchain 60/60；About 2.1.5；both bundled plugins；update/rollback receipts。
- 2.1.4 candidate k 100/100 dev-env acceptance 保留；CREATIVE 仍 BLOCKED、AUTONOMY prepared。
- candidate e/f/g/h、2.1.2(i)、2.1.3(j)、2.1.4(k) 均不得發布；僅 candidate l 可發布。

## 2.1.4 後續 source/docs 更新 — 2026-11-30（來源 commit 8ea890b）

發行二進位不變（仍為 2.1.4-release-20261201k）。本節記錄 host HEAD 8ea890b（d015f47 crash-window audit + 8ea890b acceptance）：

- candidate k 100 輪 dev-env Studio UI 驗收：100 PASS / 0 FAIL / 0 BLOCKED，0 個產品與 harness 缺陷（dev-env，非乾淨 Windows；development/ACCEPTANCE-100-v214.md）。
- 兩個 bundled plugins 已驗證；update/rollback metadata R1–R4 已修（2.1.4）。
- 採納 installer crash-window hardening（crash-window detection、staging marker、fail-closed）與測試；但 **crash-safety 仍為 HOLD**：persistent journal、recover 流程、plugin transaction、fsync ordering 尚未完成，不得宣稱 update/rollback crash-safe。
- CREATIVE 仍 BLOCKED（有效授權金鑰 + max_cost 高於估價）；AUTONOMY prepared（不建立排程）。

## 2.1.4 — 2026-12-01（patch release；來源 commit ccf617a）

Patch release on the 2.1.x line. Candidate k: 2.1.4-release-20261201k，ZIP SHA-256 63ff20a425324abd26b9d28f4f9a5bf02005a0b466c305025c95bea2ecfbce6d、114,345,471 bytes、2099 members、payload 218 files（209 selected + npr.illustration 1.2.0 + blender.npr-scene 0.4.0）、i18n 1477 keys。

### Fixed

- R1：update.cmd 會刷新 install-root version.json/install.json 的 product_version、build_id、current、previous、versions、files_verified、manifest；About 更新後顯示 2.1.4。
- R2：update 後重寫 root MANIFEST.sha256 為 installed-tree manifest（verify 覆蓋更新後 payload；smoke 顯示 manifest 2098 → 2316 rows）。
- R3：update 會安裝新 bundled plugins 並在 install.json bundled_plugins 記錄 union（npr.illustration@1.2.0 + blender.npr-scene@0.4.0）；rollback 保留兩者。
- R4：rollback 以 byte-for-byte 還原上一版 version.json/MANIFEST.sha256，並寫 receipts/rollback-<build-id>.json；update 寫 update receipt。
- 失敗的 update 為 transactional：install.json/version.json/MANIFEST.sha256/receipts 維持 byte-identical。
- 安裝／更新／回滾 smoke 67/67；About 2.1.4；兩個 bundled plugins listed/enabled；十語 1477 keys；資料保留。

### Notes

- 升級注意：已發布 2.1.3 的使用者需用 2.1.3 updater 完成那一跳；update-metadata 修正自 2.1.4 起生效。全新安裝不受影響。
- candidate e/f/g/h、2.1.2(i)、2.1.3(j) 均不得發布；僅 candidate k 可發布。
- 驗證範圍：dev-env，不是乾淨 Windows；雲端 E2E、GPU/長跑、簽章與法務仍待處理。

## 2.1.3 後續 docs 更新 — 2026-12-01（source-only；來源 commit fefc8a8）

發行二進位不變（仍為 2.1.3-release-20261201j）。本節只加入 v2.1.3 驗收文件：

- 內附插件真實 render：npr.illustration 1.2.0 PASS（deterministic 96 frames、0.5 s、360x640）；blender.npr-scene 0.4.0 以真實 Blender 5.3 render PASS（96 frames、540x960、BT.709/tv、deterministic、5.3–5.4 s；無 Blender 時 fail-closed）。
- v2.1.2 → v2.1.3 UPDATE／ROLLBACK PASS 117/117；4 個 low-severity residual：R1 update 後 metadata product_version/build_id 未刷新、R2 root MANIFEST 未替換（verify 僅覆蓋 baseline）、R3 install.json bundled_plugins 未列新安裝的 blender、R4 rollback 未寫 receipt。
- 證據：development/BUNDLED-PLUGIN-ACCEPTANCE.md、development/UPDATE-ROLLBACK-ACCEPTANCE.md。

## 2.1.3 — 2026-12-01（patch release；來源 commit f547541）

Patch release on the 2.1.x line. Candidate j: 2.1.3-release-20261201j，ZIP SHA-256 093a60776fa7f8eb0c8ff095864bb2d67d9b00b48c694fdab79f377e2d73c7eb、114,342,316 bytes、2099 members、payload 218 files（209 selected + npr.illustration 1.2.0 4 檔 + blender.npr-scene 0.4.0 5 檔）、i18n 1477 keys。

### Added

- Bundled **blender.npr-scene 0.4.0** capability plugin（full shot-duration render 修正；控制 A/B freeze_ratio 0.7902 → 0.0522；新 take 母版 143f42ad…，41.5s，9/9 verdict）。npr.illustration 1.2.0 與 blender.npr-scene 0.4.0 兩者都由 Install.cmd bootstrap 安裝，update/rollback 會重建。
- 每日產線工具（prepared）：tools/daily_production.py、tools/Daily-Production.cmd、tools/Register-DailyProductionTask.ps1；文件 development/DAILY-PRODUCTION-TASK.md。**未建立或啟用任何 Windows 排程工作**。

### Changed

- 發行包現在包含兩個 bundled plugins；v2.1.2（candidate i）在 plugin bundling 上被 2.1.3 取代。
- 產品版本識別改為 2.1.3；產品名 拍板、作者林宏達、授權 GPL-3.0 不變。
- 先前 source-only 內容全部保留：100/100 dev-env 驗收、series continuity/reuse、creative provider 整合（CREATIVE 仍 BLOCKED）、harness 與 plugins-work 原始碼。

### Notes

- candidate e/f/g/h 與 2.1.2（i）均不得發布；僅 candidate j 可發布。
- 驗證範圍：dev-env，不是乾淨 Windows；candidate j 28/28 安裝 smoke；100/100 dev-env 驗收沿用 candidate i；雲端 E2E、GPU/長跑、簽章與法務仍待處理。

## 2.1.2 後續原始碼更新 — series continuity/reuse（source-only；來源 commit 6817cac）

發行二進位不變（仍為 2.1.2-release-20261201i）。本節記錄 host HEAD 6817cac（dd47ae6 + 6817cac）的 source-only 更新：

- tools/series_state.py：deterministic 系列狀態、anti-formula（3-gram／title／structure）檢查、cast/props continuity 警告、前作 style/voice 重用；讓每一部作品成為下一部的基礎。
- tools/new_work_production.py 接線：--series/--state-root/--reuse-from/--allow-similar/--similarity-threshold/--allow-new-character。
- 已驗證：重複故事 exit 2（title_repeat + similarity 1.0 + structure）、不同故事通過（similarity 0.0197）、結構重複被擋、--allow-similar override 有記錄、前作 style sha b5594c83 與 staged director_plan/creative_binding 相符；39 個 focused tests 通過。
- 未改 app payload、未建立排程、未發布；證據 development/SERIES-CONTINUITY-EVIDENCE.md。

## 2.1.2 後續原始碼更新 — creative-provider integration（source-only；來源 commit d8f9aa5）

發行二進位不變（仍為 2.1.2-release-20261201i）。本節記錄 host HEAD d8f9aa5（faf4b05 + d8f9aa5）的 source-only 更新：

- tools/new_work_production.py 新增 --generate-provider openai|gemini，沿用既有 Studio provider settings／WritingAssistance；tools/daily_production.py 為每日 runner（未建立或啟用排程）。
- 目前 dry-run 誠實為 CREATIVE_BLOCKED：provider max_cost=0、本機儲存的 OpenAI 金鑰無效（HTTP 401）；無費用、未建立排程。
- 解鎖條件：有效且授權的 OpenAI/Gemini 金鑰 + max_cost 高於單次執行估價；CREATIVE 為 prepared（仍 blocked），AUTONOMY 為 prepared（runner 不建立排程）。
- 證據 development/CREATIVE-PROVIDER-EVIDENCE.md；provider 路徑的 focused tests 通過（34 passed）。
- 每日 runner 已文件化指令：python tools/daily_production.py --run-root <daily-run-dir>（可加 --provider/--provider-db）。

## 2.1.2 後續原始碼更新 — 2026-12-01（source-only；來源 commit 33613d3）

目前發行二進位不變：仍為 2.1.2-release-20261201i（建置來源 d5ad780）。本節只記錄公開原始碼自 d5ad780 之後的 source/docs/tests 更新（host HEAD 33613d3）：

- candidate i 100 輪 dev-env Studio UI 驗收：100 PASS / 0 FAIL / 0 BLOCKED，0 個產品缺陷（dev-env，非乾淨 Windows；報告 development/ACCEPTANCE-100-i.md）。
- blender.npr-scene 0.4.0（source-only，不進 app payload）：full shot-duration render 修正（e324f27/77d9818）。控制 A/B freeze_ratio 0.7902 → 0.0522；新 take 母帶 143f42ad…（41.5s，9/9 verdict）。
- acceptance harness 修正（799e2a2/639028d/33613d3）以公開 dev tooling 形式納入 tools/acceptance_smoke.py 與 tests/。

## 2.1.2 — 2026-12-01（patch release；來源 commit d5ad780）

Patch release on the 2.1.x line. Candidate i: 2.1.2-release-20261201i，ZIP SHA-256 ed588124fb2c7951df5966d91765fd6239107415197a8e4749fa5d8db9f6dc55、114,320,354 bytes、2094 members、payload 213 files（含 bundled npr.illustration 1.2.0）、i18n 1477 keys。

### Fixed

- 程式檔案被鎖定時的卸載重試：Uninstall.ps1 最後才移除 install\ 與 install.json（install\Uninstall.ps1 為最後一個檔案）。任何檔案無法移除時保留 install\Uninstall.ps1、install.json 與 launcher，Uninstall.cmd 可在鎖定解除後直接重試；receipt 新增 retry_needed/retry_hint/backend，launcher_removal 回報 kept-for-retry。
- 已記錄的 Studio backend 會在動到 runtime 前安全停止（20 秒上限、僅限 install root 內的程序）；root 內無法辨識的程序會在刪除任何檔案前停止卸載並提示重試；root 外的 foreign pid 不受影響。
- 回歸測試：8 個真實 Install.cmd/Uninstall.cmd lifecycle 測試（含 locked-file retry → reinstall、recorded-backend stop、foreign-pid safety）；install smoke 27/27（含 locked-file → retry → reinstall）。
- 2.1.1 的 I05 reinstall、H10 草稿還原、J02 CSS 去重、i18n 1477 同步與 bundled npr.illustration 1.2.0 全部保留。

### Notes

- 產品版本識別改為 2.1.2；產品名 拍板、作者林宏達、授權 GPL-3.0 不變。
- candidate e（私有頻道標籤）、candidate f（F09/F10）、candidate g（I05）、candidate h（locked-file uninstall edge case）均不得發布；僅 candidate i 可發布。
- 驗證範圍：dev-env，不是乾淨 Windows；修正後 harness 先前回報 97/100，candidate i focused rerun 進行中；雲端 E2E、GPU/長跑、簽章與法務仍待處理。

## 2.1.1 — 2026-12-01（已被 2.1.2 取代於 locked-file uninstall 邊界）

## 2.1.1 — 2026-12-01（patch release；來源 commit bc5f7b3）

Patch release on the v2.1.0 line. Candidate h: 2.1.1-release-20261201h，ZIP SHA-256 4aed2d1233b50706364c6e28bb1e9750ad800b9da7603f80521667cbb857ea25、114,318,133 bytes、2094 members、payload 213 files（含 bundled npr.illustration 1.2.0）、i18n 1477 keys。

### Fixed

- I05：卸載後立即重裝到同一 root 失敗（Install.cmd rc 1、Uninstall.cmd 缺失、install.json 未寫入）。Uninstall.cmd 在 return 前自刪 launcher（僅 rc 0、無 detached timer）；Uninstall.ps1 最後才移除 install.json；Install.ps1 先收完整 ffprobe 輸出再取第一行；新增真實 installer-lifecycle 回歸測試，安裝 smoke 25/25（含 reinstall 回歸）。
- H10：重新載入後未保存的單鏡草稿遺失 → studio.js 草稿 autosave/restore。
- J02：home.css/studio.css 重複 CSS 去重。
- v2.1.0 線的 F09/F10：200 空首集 API 不再顯示讀取錯誤，改渲染空狀態（已含於本 2.1.1 lineage）。
- i18n：首集字串後目錄重新同步至 1477 keys，既有譯文重映射，extract/check 對等。

### Notes

- 產品版本識別改為 2.1.1（/api/about、install/update receipt、version.json、production/release.json）；產品名 拍板、作者林宏達、授權 GPL-3.0 不變。
- candidate e（私有頻道標籤）、candidate f（F09/F10）、candidate g（I05）均不得發布；僅 candidate h 可發布。
- 驗證範圍：dev-env，不是乾淨 Windows；修正後 harness 先前回報 97/100，candidate h focused rerun 進行中；雲端 E2E、GPU/長跑、簽章與法務仍待處理。

## 2.1.0 — 已被 2.1.1 patch release 取代


最終候選為 2.1.0-release-20261201h（來源 bc5f7b3，ZIP SHA-256 4aed2d1233b50706364c6e28bb1e9750ad800b9da7603f80521667cbb857ea25、114,311,957 bytes、2,094 members）。candidate e（20261201e）含私有頻道標籤、candidate f（20261201f）含 F09/F10 發行阻斷缺陷，兩者均已作廢，不得發布。

### Added

- 可攜自含發行契約：ZIP 內附 CPython 3.14.10 embeddable、31 個固定版本 Python wheels、FFmpeg 9.0.2 GPL 子集，以及 bundled npr.illustration 1.2.0 能力插件（4 檔，GPL-3.0-only，安裝時 bootstrap 至 data/plugins）；per-user 安裝，不需管理員、系統 Python 或安裝時網路。
- Install.cmd、Start.cmd、Uninstall.cmd、update.cmd 與 bin/clapperboard.py 控制工具；安裝時逐檔驗證，卸載預設保留資料，更新與回滾以原子切換版本指標。
- 插件中心：plugin registry/host/deps/dispatch/recommend，安裝、啟用、更新、回滾與移除本機插件。
- 資源庫、模型設定檔、修復助手、About 與 Plugins 介面；十語教學目錄。
- 安全控制：階段邊界暫停／取消、鎖定產物非致命、creative card 綁定與 A/B 證據（creative_binding、auto_producer 控制）。
- 每日產線監看（daily_production）與前端 API 契約盤點（docs/FRONTEND-API-CONTRACT.md）。
- 發行工具鏈與排除掃描器（tools/release/）；確定性來源快照與建置紀錄。

### Changed

- 發行身分：產品版本 2.1.0；發行 epoch 2026-12-01T00:00:00+08:00；產品名稱 拍板 / Clapperboard；授權 GPL-3.0-only；作者林宏達。
- 媒體工具路徑改由已安裝應用根與內附 runtime 解析，不再依賴建置機器的開發路徑。
- 十語 UI 目錄由修補後來源重新產生；本公開樹與最終候選同為 1475 keys（新增鍵以來源翻譯補齊）。
- 正式執行閘門在發行版改讀資料目錄的 execution-policy.json；沒有政策檔時預設阻擋。

### Fixed

- 後端可靠性：crash recovery、schema migration 與 plugin timeout 修正。
- 前端 round 2：插件資源列、本地化 onboarding 階段、成功 chip、零上限費用提示、sticky dialog header。
- anti-slop 81–110 主品質稽核整合與 creative-card A/B 證據；new-work runner 的 plugin-bootstrap provenance 與 WAL checkpoint。
- 對白窗口依實際鏡頭長度上限；human artifact lock/adopt/reject 加入 token/revision 寫入圍籬；pending take 採用鏡頭窗口。
- 確定性核心：統一交付判定（ls5-delivery-verdict/1）、BT.709 交付色彩標記、持久順序不變量（PERSISTED_ORDER_INVALID）。
- 首次啟動缺陷 D1–D8 與資源庫、推薦與標籤的 D5–D7 驗收缺陷修正。

### Removed

- 私人製作產線、私有故事正典、鎖定對白與時序表、頻道與帳號識別資料不進入公開原始碼與發行包。
- 三個已退役模組（voai.py、voai_trials.py、comfy_workflow_studio.py）與其前端資源移除。
- 發行包不再需要外部 wheelhouse 或系統 Python。

### Known limitations

- 乾淨 Windows（Windows Sandbox／標準使用者）驗收未執行；現有 100 輪 Studio UI smoke 為 dev-env（非乾淨 Windows）。
- 雲端 E2E 未驗證：本機儲存的 OpenAI 金鑰無效（HTTP 401 KEY_REJECTED），未產生費用。
- CREATIVE／AUTONOMY 創作文本生成為 BLOCKED：無可授權的生產模型來源；需使用者提供有效金鑰或授權模型安裝。
- 未包含模型權重、ComfyUI 或 llama.cpp 引擎；GPU 生成與模型下載需另行安裝與驗收。
- 未簽章：Windows 會顯示未簽章警告。
- 私有 lazy import 的兩個模組（storyboard_handoff.py、production/locked_dialogue_review.py）在呼叫私有產線功能時不支援；公開樹未包含那些私有模組。

## 2.0.2 — 歷史 MIT 授權終點

v2.0.2 以前以 MIT 授權發布；該授權不因後續 GPL-3.0-only 而撤回，原文保留於 LICENSES/LS5-through-v2.0.2-MIT.txt。

## 2.0.0-rc.3 — 2026-11-29（已被 2.1.0 取代）

以外部 Python 3.14 與 wheelhouse 安裝的發行候選；私有對白自發行包移除，十語目錄重新產生。
