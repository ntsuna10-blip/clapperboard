# Release evidence — Clapperboard (拍板) 2.1.8

This file records how the public source tree for Clapperboard 2.1.8 was
prepared and what was verified before Commander review. It is written in the
public tree on purpose: it is not a substitute for the GitHub Release notes or
for the build receipt of the distributed package.

## 1. Source identity

| Item | Value |
|---|---|
| Product | Clapperboard (拍板) 2.1.8 (2.1.8-release-20261201o) |
| Public source commit | b85c631 (host integrated tree, 2.1.8 source + acceptance docs) |
| Release binary | 2.1.8-release-20261201o (114425622 B, SHA-256 3467ad76e1c7df9c30db0ea413f51ec1a6b01da580c645c125aaaaa1bda6654b, 2105 members) |
| Source tree construction | release-mode application payload of the 2.1.8 build line exported from the integrated tree at the commit above, plus the public tests, tools and documentation subset |
| Application payload | 213 files: 209 selected source files plus the 4 bundled npr.illustration 1.2.0 plugin files; private production pipelines, story canon, media, model weights and internal records are excluded |
| Public tree files (this evidence file excluded) | 452 |
| Public tree bytes (this evidence file excluded) | 7407890 |
| Application tree SHA-256 (all files except this evidence file) | 92c5b309819267960e1312adda76b161bc9b0420f46fe8cb8b05d70090837d51 |

## 2. License material

| Item | Value |
|---|---|
| License | GNU GPL-3.0-only |
| Copyright | Copyright (c) 2026 林宏達 |
| LICENSE bytes / SHA-256 | 35149 / 3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986 |
| Compared with | release overlay GPL text (match), candidate package LICENSE (match), repository LICENSE after CRLF normalization (match; the working copy on disk stores CRLF and therefore has the hash 230184f60bae2feaf244f10a8bac053c8ff33a183bcc365b4d8b876d2b7f4809) |
| Historical grant | v2.0.2 and earlier: MIT, kept verbatim in LICENSES/LS5-through-v2.0.2-MIT.txt |
| Third-party material | THIRD_PARTY_NOTICES.md, THIRD_PARTY_LICENSES.json, LICENSES/ (4 texts); written offer for the bundled binaries in SOURCE-OFFER.md |

## 3. Exclusion scan

| Item | Value |
|---|---|
| Files scanned | 453 of 453 (every file is read; text files are content-scanned, the path/suffix/name whitelist covers the rest) |
| Verdict | passed |
| Hits | 0 |
| Allowlisted | 38 (historical MIT notice, product revocation-policy constants, private-key detector literal, synthetic test fixtures, generic OS example paths and the published scanner rule definitions; each entry has a written reason) |
| Rules | shape-based rules: absolute drive/user-home paths, workspace references, machine username, internal worktree names, key/token shapes, internal work-order and agent labels, private story/character/channel identifiers. The private identifier lists used by the internal build are not reproduced in this public tree. |
| Per-file hashes | release-tree-manifest.sha256 next to this tree (local preparation evidence, not committed) |

## 4. Repository checks performed

| Check | Result |
|---|---|
| Markdown relative links | 142 checked, 0 broken, 0 insecure |
| UI catalogs | 10 locales x 1475 keys, status complete, placeholder parity, private-identifier removal: all pass (tools/i18n/check.py) |
| Catalog drift | tools/i18n/extract.py --check passes against the patched sources |
| Development archive | tools/check_development_archive.py returns 0: 12 entries, 164 evidence references, 68 relative links; commit dates degrade to recorded-provenance warnings by design in an exported repository |
| Test collection | 769 tests collected, 0 collection errors |
| Focused test run | 140/140 pass: release identity, public surfaces, development archive, i18n, frontend API contract, safe control |
| App imports | production.release_info returns 2.1.8 / 林宏達 / GPL-3.0; studio imports successfully |
| Secret/credential files | none in the tree (path and suffix rules) |
| Binary archives | none (the distributable ZIP is a GitHub Release asset, never committed) |

## 5. Final release candidate

| Item | Value |
|---|---|
| Build id | 2.1.8-release-20261201o (final candidate) |
| Source commit | b85c631a7044c99fa5e0070f5ea50f199401be6d (this repository source and package base) |
| ZIP asset | clapperboard-2.1.8-release-20261201o.zip (2105 members) |
| ZIP bytes | 114425622 |
| ZIP SHA-256 | 3467ad76e1c7df9c30db0ea413f51ec1a6b01da580c645c125aaaaa1bda6654b |
| Package files | 2099 files |
| Package scan | passed, 0 hits, 27 allowlisted; integrity gates and both plugin gates passed (candidate j) |
| Install smoke | 86/86 checks: about=2.1.8, both bundled plugins listed/enabled, ten locales @1477, locked-file uninstall retry, reinstall restores both plugins, data kept (candidate j) |
| Bundled plugin | npr.illustration 1.2.0 (4 files) and blender.npr-scene 0.4.0 (5 files) in the payload; installed to <root>/data/plugins by bootstrap-plugins; GPL-3.0-only, sanitized public author label |
| Runtime | bundled CPython 3.14.10, 31 pinned wheels, FFmpeg n9.0.2-49-gc179411bbb |
| Reproducible | see the candidate g build record |

Privacy note: candidates e (private channel label), f (F09/F10), g (I05), h (locked-file uninstall edge) and 2.1.2 (i, superseded for plugin bundling) MUST NOT be published. Candidate j is the 2.1.8 patch release and the only publishable build.

## 5b. Post-release source-only update (33613d3)

- candidate i 100-round dev-env Studio UI acceptance: 100 PASS / 0 FAIL / 0 BLOCKED, 0 product defects (report: development/ACCEPTANCE-100-i.md).
- blender.npr-scene 0.4.0 source-only plugin work (not in the app payload): full shot-duration render fix; controlled A/B freeze_ratio 0.7902 → 0.0522; new take master 143f42ad… (41.5 s, 9/9 verdict).
- Acceptance harness fixes included as public dev tooling under tools/acceptance_smoke.py and tests/.

## 5c. Creative-provider integration (source-only, d8f9aa5)

- tools/new_work_production.py --generate-provider openai|gemini reuses the existing Studio provider settings/WritingAssistance; tools/daily_production.py is a prepared daily runner (no schedule created/enabled).
- Dry-run status is honestly CREATIVE_BLOCKED: provider max_cost=0 and the stored OpenAI key is invalid (HTTP 401); no cost, no schedule. Unlock: valid authorized OpenAI/Gemini key plus max_cost above the single-run estimate. Evidence: development/CREATIVE-PROVIDER-EVIDENCE.md. CREATIVE=prepared/blocked, AUTONOMY=prepared.

## 5d. Series continuity/reuse (source-only, 6817cac)

- tools/series_state.py: deterministic series state with anti-formula 3-gram/title/structure gates, continuity cast/props warnings and prior style/voice reuse, so each work becomes the basis of the next. new_work_production.py wires --series/--state-root/--reuse-from/--allow-similar/--similarity-threshold/--allow-new-character.
- Verified: duplicate story exits 2 (title_repeat + similarity 1.0 + structure); distinct story passes (similarity 0.0197); structural repeat blocked; --allow-similar override recorded; reuse prior style sha b5594c83 matches staged director_plan/creative_binding; 39 focused tests passed. Evidence: development/SERIES-CONTINUITY-EVIDENCE.md. No app payload/schedule/release changes.

## 5e. Bundled-plugin and update/rollback acceptance (source-only, b85c631)

- npr.illustration 1.2.0 real render PASS (deterministic 96 frames, 0.5 s, 360x640).
- blender.npr-scene 0.4.0 real Blender 5.3 render PASS (96 frames, 540x960, BT.709/tv, deterministic, 5.3–5.4 s; fail-closed without Blender).
- v2.1.2 → v2.1.8 UPDATE/ROLLBACK PASS 117/117 with 4 low-severity residuals: R1 update metadata product_version/build_id not refreshed; R2 root MANIFEST not replaced so verify covers baseline only; R3 install.json bundled_plugins missing the newly installed blender entry; R4 rollback writes no receipt.
- Evidence: development/BUNDLED-PLUGIN-ACCEPTANCE.md, development/UPDATE-ROLLBACK-ACCEPTANCE.md. No app/binary change; asset remains 2.1.8-release-20261201o.

## 5g. Update/rollback metadata fix (2.1.8, b85c631/247b865)

- update.cmd refreshes install-root version.json/install.json (product_version, build_id, current, previous, versions, files_verified, manifest); root MANIFEST rewritten as installed-tree manifest (smoke 2098→2316 rows), so verify covers the updated payload; bundled_plugins union records both npr.illustration@1.2.0 and blender.npr-scene@0.4.0; update writes an update receipt.
- rollback restores previous version.json/MANIFEST.sha256 byte-for-byte and writes receipts/rollback-<build-id>.json; failed update is transactional.
- Caveat: users on published 2.1.3 must use the 2.1.3 updater for that one hop; the fix applies from 2.1.8 onward. Smoke 86/86; about 2.1.8; both plugins.

## 5h. 2.1.8 acceptance and crash-window hardening (source/docs, b85c631)

- candidate k 100-round dev-env Studio UI acceptance: 100 PASS / 0 FAIL / 0 BLOCKED, 0 product and harness defects (dev-env, not clean Windows; development/ACCEPTANCE-100-v214.md). Both bundled plugins verified; update/rollback metadata R1-R4 fixed in 2.1.8.
- Installer crash-window hardening adopted in clapperboard.py (detection, staging marker, fail-closed) with tests. **Crash-safety HOLD:** update/rollback is not yet crash-safe — no persistent journal/recover path, no mutual exclusion/full recovery, plugin installation is not a single transaction, fsync ordering incomplete. Never claim crash-safe.
- CREATIVE BLOCKED; AUTONOMY prepared (no schedule created). Binary unchanged: 2.1.8-release-20261201o.

## 5j. 2.1.8 restartable plugin recovery and voice formal acceptance (b85c631/b85c631)

- Restartable plugin recovery: plugin staging temp moved outside the live tree, journaled plugin operations, restartable recovery, v3 journal/recover; update metadata fixes retained. Smoke 86/86; both bundled plugins; receipts.
- HOLD accepted constraints: Windows power-loss/directory ordering unproven; uncooperative external writers; 2.1.3→2.1.8 hop still old installed updater; fresh Install.ps1 outside journal; synthetic/stub tests. NO crash-safe/power-loss claim.
- Voice 1.1.0 source-only NOT bundled. Formal acceptance: formal data rev 47; two same-spec takes identical TTS 4/4 and shot plan 378f/306f → 684f/28.5s; both veredict PASS; video bytes differ (not claimed identical). Evidence: development/VOICE-FORMAL-ACCEPTANCE.md.

## 5k. 2.1.8 migration, music bed and plugin recovery (b85c631)

- Migrate.cmd one-shot control-plane migration for shipped 2.1.3/2.1.4/2.1.5 installs (journaled, Studio gate, --resume/--rollback-migration, receipt); real smoke 2.1.3→2.1.8 rc0 and rollback-migration restore, data intact.
- Restartable plugin recovery / v3 journal / update metadata fixes retained. Smoke 86/86; toolchain 66/66; about 2.1.8; both bundled plugins; receipts.
- Optional deterministic music-bed mix (production/series_music.py); 37 s theme asset NOT shipped (local-only); music bed did not reduce dialogue.
- HOLD: not crash-safe/power-loss-safe; plugin-temp kill fixed for tested boundaries but power-loss/directory ordering unproven; external writers; direct payload/old update.cmd bypass (Migrate documented); fresh Install.ps1 outside journal; synthetic/stub tests. Voice/ASR: local ASR cannot transcribe voice.voxcpm2 output (Microsoft TTS transcribable) — separate investigation; voice plugin not bundled.

## 5l. Source-only docs refresh after 2.1.8 (b85c631)

- VoxCPM2 sample-rate fix (voice plugin 1.1.1 source-only): writes model output 48 kHz instead of a 16 kHz label.
- Old new-work masters from voice 1.0.0/1.1.0 are invalid for delivery due the 16 kHz label; 11 old masters preserved, not deleted. New valid master b03b6f51...: 10.583 s, PASS 9/9.
- MAXIMUM CORE INTELLIGENCE work order integrated; plugin-ecosystem and core-autonomy reconciliation reports plus voice/music final evidence added. Tests: tests/test_voice_rate_fix.py.
- Binary unchanged: 2.1.8-release-20261201o (ZIP SHA-256 3ef35a9b...); the ZIP does not contain the voice plugin; no app payload/binary/schedule/release change.

## 5n. 2.1.8 acceptance and R1 dev-tool fix (175e8b7)

- candidate o accepted 100/100 dev-env Studio rounds, 0 product/harness defects; About 2.1.8, both bundled plugins, capabilities 52, ten locales 1500 keys, privacy 0.
- Plugin ecosystem acceptance 9 PASS / 1 PARTIAL / 0 FAIL; real multi-plugin run master c7a53414...; 16k gate FAIL / 48k gate PASS; retired rejection; plugin centre evidence.
- R1 dev-tool fix: content-pack cut_ms applied to style-less long stories; explicit style/no-pack byte-identical; tools/new_work_production.py only (not shipped payload); binary unchanged 2.1.8-release-20261201o (3467ad76...).

## 6. Validation scope and verified state

Environment label for acceptance: **dev-env (not clean Windows)**. Do not
upgrade this claim.


- Package gates verified on candidate j: exclusion scan 0 hits, integrity gates and both plugin gates passed, install smoke 86/86 (both plugins listed/enabled, ten locales at 1477 keys, locked-file uninstall retry, reinstall restores both plugins).
- Dev-env 100-round Studio UI smoke harness (Playwright + system Chrome, public UI only): the harness and scenario contract are established; the fixed dev-env harness previously reported 97/100; the focused candidate-i rerun is in progress. The latest recorded public snapshot is candidate c's 35/100 partial run (PASS 24 / FAIL 11 / 65 not executed; most FAILs were harness assertion defects fixed afterwards). This evidence does not claim a passing 100/100 result and does not claim clean-Windows acceptance.
- i18n: 1475 keys, ten locales complete, placeholder parity and leak checks pass.
- App smoke and focused tests: 769 tests collect, 140/140 focused pass.

Not verified, and therefore not claimed as passing:

- Clean Windows acceptance: Windows Sandbox and a standard non-admin user without preinstalled Python were not available. The acceptance harness records the environment as dev-env.
- Cloud end-to-end: the locally stored OpenAI key returned HTTP 401 (KEY_REJECTED) on 2026-11-29; no cost was incurred. Needs a valid authorized key.
- CREATIVE/AUTONOMY: creative text generation is BLOCKED pending a valid authorized creative model source. No production local text-model runtime is installed; the local GGUF routes are retired and llama.cpp is excluded from production. Development-time interactive generation is not production autonomy.
- GPU production: ComfyUI end-to-end generation, model/LoRA download and resume, sleep/resume continuation, long scheduled masters and the full D1-D8 regression require a physical GPU machine.
- Install path edges: CJK/space/long install paths, non-D drives, low disk space and strict offline installation were not exercised.
- Authenticode signing and SmartScreen behavior: not signed; verify the release SHA-256.

## 7. Bundled capability plugin

The final release ZIP ships the optional npr.illustration 1.2.0 capability
adapter in the payload (4 files under the installed app plugins directory,
23,241 B). The same sanitized copy is published in this repository under
plugins/npr.illustration/1.2.0/ (manifest.json, adapter.py, picture.py, README.md).
Install.cmd runs clapperboard.py bootstrap-plugins to install it into
<root>/data/plugins/npr.illustration/versions/1.2.0 and records
install.json bundled_plugins = npr.illustration@1.2.0. Update and rollback
re-run the bootstrap idempotently and never downgrade. Only 1.2.0 is bundled.
The plugin is GPL-3.0-only with a sanitized public author label and resolves
FFmpeg from LS5_FFMPEG / PATH / LS5_RUNTIME_DIR / LS5_ROOT rather than a build
path. blender.npr-scene 0.3.0 remains source-only plugin work and is not
distributed.

## 8. Known limitations

- The two modules that lazily import private production pipelines (storyboard_handoff.py and production/locked_dialogue_review.py) do not support those private features in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled; generation features stay unavailable until the user supplies them.
- The release toolchain record does not include the build-machine patch inputs; the published source already contains the release-mode fixes.
- The historical MIT notice keeps its original pseudonym verbatim as a legal notice.

## 9. Publication status

Local preparation only: no GitHub repository was created, no push and no
publish was performed. Candidate build artifacts under the local release-build
directory were not modified. The exact commands for Commander are recorded
outside the repository, next to this tree, together with the initial commit
message template.
