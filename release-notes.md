# Clapperboard 拍板 2.1.8

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.8
- Build id: 2.1.8-release-20261201o
- Source commit: b85c63198da9b771cd0d600389ef4f11b3a65462
- ZIP asset: clapperboard-2.1.8-release-20261201o.zip (2105 members)
- ZIP bytes: 114425622
- ZIP SHA-256: 3467ad76e1c7df9c30db0ea413f51ec1a6b01da580c645c125aaaaa1bda6654b
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published (e/f/g/h, 2.1.2/i, 2.1.3/j, 2.1.4/k, 2.1.5/l, 2.1.6/m, 2.1.7/n). Candidate o is the 2.1.8 release and the only publishable build.

## Source-only docs update after the 2.1.8 release (175e8b7)

The binary release is unchanged: the current asset remains 2.1.8-release-20261201o (ZIP bytes/sha above, SHA-256 3467ad76...). This refresh adds acceptance evidence and a dev-tool-only R1 fix; R1 is NOT in the shipped payload.

- 2.1.8 candidate o accepted: 100/100 dev-env Studio rounds (0 product/harness defects); About 2.1.8, both bundled plugins, capabilities catalog 52 entries, ten locales at 1500 keys, privacy-marker scan 0.
- Plugin ecosystem acceptance: 9 PASS / 1 PARTIAL / 0 FAIL; real multi-plugin run master c7a53414...; 16 kHz gate FAIL and 48 kHz gate PASS; retired entries rejected; plugin centre evidence verified.
- R1 dev-tool fix: content-pack cut_ms is now applied to style-less long stories; explicit-style and no-pack cases remain byte-identical. This is development tooling only (tools/new_work_production.py), not shipped app code; the 2.1.8 ZIP is unchanged.
- New docs: development/ACCEPTANCE-100-v218.md, development/PLUGIN-ECOSYSTEM-ACCEPTANCE.md, development/RESULT-content-pack-clamp.md.

## What this release adds (v2.1.7 -> v2.1.8, MAXIMUM CORE INTELLIGENCE first release)

| Area | Change in 2.1.8 |
|---|---|
| Capability catalog + retired gate | One identity table with a retired gate: 52 entries, 10 retired; obsolete comfy/llama/voai paths cleaned; structured resolver. |
| Deterministic discovery / fallback | Discovery now produces a deterministic candidate chain with recorded fallback. |
| Plugin effectiveness ledger | Installed/loaded/invoked/effective evidence ledger; plugin compatibility, verified uses and effect evidence (P3/P5). |
| Plugin-centre evidence UI | UI evidence panel plus ten-locale keys; UI locale set now carries 1500 keys across all ten locales. |
| Content packs (L0/L1) | Read-only L0/L1 content-pack loader and content.ls5-core style consumer (P4). |
| Voice output sanity gate | Catches rate/duration/ASR-inconsistent voice takes before ASSEMBLE; 48 kHz output contract enforced, 16 kHz takes fail; ASR checks. |
| Scheduled audio contract | Approved audio contract enforced in scheduled production plus advisory recognition (S2). |
| Retained | Restartable plugin recovery, journal/recover v3, update metadata fixes, Migrate.cmd migration path and optional deterministic music-bed logic are retained. |
| Gates | New capability gate and smoke: 86/86; about = 拍板 / 2.1.8 / 林宏達 / GPL-3.0; both bundled plugins installed/listed/enabled. |

## HOLD — accepted constraints (no crash-safe / power-loss claim; unchanged)

The 2.1.7 HOLD constraints remain unchanged in 2.1.8:

- Plugin-temp kill is fixed for tested boundaries, but Windows power-loss behaviour and filesystem directory ordering remain unproven.
- Uncooperative external writers are not handled; direct payload edits and the old update.cmd can bypass the control plane (Migrate.cmd is the documented path for shipped 2.1.3/2.1.4/2.1.5 installs).
- A fresh Install.ps1 run remains outside the lifecycle journal.
- Recovery and migration paths are exercised by synthetic tests and a stub runtime, not exhaustive real-machine crash testing.

Do not describe 2.1.8 as crash-safe or power-loss-safe.

## Voice / master notes

- Voice plugin 1.1.1 is **source-only and NOT bundled** in this ZIP; bundled plugins remain npr.illustration 1.2.0 (4 files) and blender.npr-scene 0.4.0 (5 files).
- Voice plugin 1.1.1 fixes the sample-rate contract: it writes the model output 48 kHz (not a 16 kHz label). The new output sanity gate rejects inconsistent 16 kHz takes.
- Old new-work masters from voice plugin 1.0.0/1.1.0 are invalid for delivery due the 16 kHz label; 11 old masters are preserved, not deleted.
- Valid master: b03b6f51... - 10.583 s, PASS 9/9.

## Install / migrate (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.8-release-20261201o.zip and clapperboard-2.1.8-release-20261201o.zip.sha256 from the assets below.
2. Verify the hash: Get-FileHash .\clapperboard-2.1.8-release-20261201o.zip -Algorithm SHA256
3. Fresh install: extract and run Install.cmd (per-user, no admin).
4. Existing shipped 2.1.3/2.1.4/2.1.5 install: run Migrate.cmd from the extracted package (journaled; --resume / --rollback-migration; receipt written).
5. Run Start.cmd; update.cmd <package> / update.cmd --rollback for later updates; Uninstall.cmd keeps data (locked-file retry).

## Validation scope

Environment label: dev-env (not clean Windows). Do not upgrade this claim.

- Package exclusion scan (candidate o): 0 hits; private-marker gate 0 hits; both bundled plugin gates passed.
- Capability gate and install/update/rollback smoke: 86/86; about 2.1.8; both bundled plugins; receipts.
- Prior evidence retained: 100/100 dev-env Studio acceptance (2.1.4 candidate k), real bundled-plugin renders, v2.1.2->v2.1.3 117/117 update/rollback acceptance with R1-R4 fixed in 2.1.4, migration real smoke.
- Cloud E2E: NOT verified - stored OpenAI key rejected HTTP 401; no cost.
- CREATIVE: BLOCKED (valid authorized OpenAI/Gemini key + max_cost above quoted estimate required). AUTONOMY: prepared; no schedule enabled.
- GPU/ComfyUI E2E, model download/resume, sleep-resume, long masters: NOT verified.
- Clean Windows/Sandbox, standard non-admin user, CJK/space/long paths, low disk, strict offline install: NOT verified.
- Authenticode signing: deferred; verify SHA-256. Legal sign-off for CPython/wheels/FFmpeg/bundled plugins remains a maintainer decision.

## Known limitations

- Not crash-safe / power-loss-safe; HOLD constraints above.
- Local ASR cannot transcribe voice.voxcpm2 output while approved Microsoft TTS is transcribable - separate investigation; voice plugin not bundled.
- Lazy private-pipeline imports in storyboard_handoff.py and production/locked_dialogue_review.py; those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled.

## Licensing

Copyright (c) 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 and blender.npr-scene 0.4.0 plugins. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.
