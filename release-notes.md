# Clapperboard 拍板 2.1.7

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.7
- Build id: 2.1.7-release-20261201n
- Source commit: 7cc7a3677ca4ff5ae6220799f51b3647b52e3cfb
- ZIP asset: clapperboard-2.1.7-release-20261201n.zip (2101 members)
- ZIP bytes: 114368135
- ZIP SHA-256: 3ef35a9b434dedd0d91d9d124d3d4acdeb2867709674d9dc5e5d95e7204917b4
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published (e/f/g/h, 2.1.2/i, 2.1.3/j, 2.1.4/k, 2.1.5/l, 2.1.6/m). Candidate n is the 2.1.7 patch release and the only publishable build.

## Source-only docs update after the 2.1.7 release (ced16b4)

The binary release is unchanged: the current asset remains 2.1.7-release-20261201n (ZIP bytes/sha above, SHA-256 3ef35a9b...). This public source tree was refreshed to host HEAD ced16b4 (docs-only commits on top of code a5a0d62); the ZIP does not contain the voice plugin.

- VoxCPM2 sample-rate fix (voice plugin 1.1.1, source-only): the plugin now writes the model output sample rate (48 kHz) instead of a 16 kHz label.
- Old new-work masters invalid for delivery: masters produced with voice plugin 1.0.0/1.1.0 carry the 16 kHz label and are invalid for delivery. 11 old masters are preserved, not deleted.
- New valid master: b03b6f51... - 10.583 s, PASS 9/9.
- MAXIMUM CORE INTELLIGENCE work order integrated: new highest work order development/MAXIMUM-CORE-INTELLIGENCE.md, with plugin-ecosystem and core-autonomy reconciliation reports added.
- New evidence docs: development/VOICE-MUSIC-FINAL.md, development/PLUGIN-ECOSYSTEM-RECONCILIATION.md, development/CORE-AUTONOMY-RECONCILIATION.md, development/RESULT-final-master.md, tests/test_voice_rate_fix.py, plugins-work/voice-voxcpm2-v1.1.1/.
- No app payload/binary/schedule/release change; voice plugin remains source-only and NOT bundled.

## What this patch release adds (v2.1.6 → v2.1.7)

| Aspect | Change in 2.1.7 |
|---|---|
| **Migrate.cmd — one-shot control-plane migration** | New Migrate.cmd migrates shipped 2.1.3/2.1.4/2.1.5 installs to the current control plane: journaled, Studio gate, --resume and --rollback-migration, migration receipt. Real smoke migrated a 2.1.3 install to 2.1.7 rc0 and rollback-migration restored it; data intact. |
| Restartable plugin recovery / update metadata | Carried forward from 2.1.6 (restartable plugin recovery v3 journal/recover, update metadata/manifest/rollback fixes). |
| Optional deterministic music bed | New production/series_music.py adds an optional deterministic music-bed mix (series theme) to the new-work pipeline. The 37-second theme asset is **NOT shipped** in the ZIP (local-only); the mix is opt-in. |
| Bundled plugins | Both bundled plugins remain: npr.illustration 1.2.0 (4 files) and blender.npr-scene 0.4.0 (5 files). Payload 219 files = 210 selected + 4 + 5. |
| Smoke / toolchain | Install/update/rollback + migration smoke **84/84**; toolchain checks **66/66**; about = 拍板 / 2.1.7 / 林宏達 / GPL-3.0; both bundled plugins installed/listed/enabled; update/rollback and migration receipts written. |

## HOLD — accepted constraints (no crash-safe / power-loss claim)

Crash/restart safety improves for the tested boundaries but remains **guarded, not crash-safe**:

- Plugin-temp kill is fixed for the tested boundaries (restartable recovery), but Windows power-loss behaviour and filesystem directory ordering remain unproven.
- Uncooperative external writers are not handled.
- Direct payload edits and the old update.cmd can bypass the new control plane; Migrate.cmd is the documented path for shipped 2.1.3/2.1.4/2.1.5 installs.
- A fresh Install.ps1 run remains outside the lifecycle journal.
- Recovery and migration paths are exercised by synthetic tests and a stub runtime, not exhaustive real-machine crash testing.

Do not describe 2.1.7 as crash-safe or power-loss-safe.

## Music bed and voice/ASR note

- Optional deterministic music-bed mix: opt-in; the 37 s series theme asset is local-only and **not shipped**. The music bed did not reduce dialogue in the probe.
- Local ASR could not transcribe audio produced by the voice.voxcpm2 plugin while it could transcribe approved Microsoft TTS; this is a separate investigation and not claimed as resolved. The voice plugin 1.1.0 remains source-only and **NOT bundled**.

## Install / migrate (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.7-release-20261201n.zip and clapperboard-2.1.7-release-20261201n.zip.sha256 from the assets below.
2. Verify the hash:
       Get-FileHash .\clapperboard-2.1.7-release-20261201n.zip -Algorithm SHA256
3. Fresh install: extract and run Install.cmd (per-user, no admin).
4. Existing shipped 2.1.3/2.1.4/2.1.5 install: run Migrate.cmd from the extracted package. It is journaled and supports --resume and --rollback-migration; a migration receipt is written.
5. Run Start.cmd; update.cmd <package> / update.cmd --rollback for subsequent updates; Uninstall.cmd keeps data (with locked-file retry).

## Bundled capability plugins

- npr.illustration 1.2.0 (4 files, GPL-3.0-only) — real render PASS (deterministic 96 frames, 0.5 s, 360×640).
- blender.npr-scene 0.4.0 (5 files, GPL-3.0-only) — real Blender 5.3 render PASS (96 frames, 540×960, BT.709/tv, deterministic, 5.3–5.4 s; fail-closed without Blender).
Both are sanitized bundled copies. Source-only plugin work (voice 1.1.0 etc.) remains under plugins-work/ and is not distributed.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate n): 0 hits; private-marker gate 0 hits; both bundled plugin gates passed.
- Install/update/rollback + real migration smoke: 84/84; toolchain 66/66; about 2.1.7; receipts.
- Dev-env 100-round Studio UI acceptance (2.1.4 candidate k): 100 PASS / 0 FAIL / 0 BLOCKED, 0 product and harness defects.
- Cloud E2E: NOT verified — stored OpenAI key rejected HTTP 401; no cost.
- CREATIVE: BLOCKED (valid authorized OpenAI/Gemini key + max_cost above quoted estimate required). AUTONOMY: prepared; no schedule enabled.
- GPU/ComfyUI E2E, model download/resume, sleep-resume, long masters: NOT verified.
- Clean Windows/Sandbox, standard non-admin user, CJK/space/long paths, low disk, strict offline install: NOT verified.
- Authenticode signing: deferred; verify SHA-256. Legal sign-off for CPython/wheels/FFmpeg/bundled plugins remains a maintainer decision.

## Known limitations

- Not crash-safe / power-loss-safe; HOLD constraints above.
- Local ASR incompatibility with voice.voxcpm2 output is unresolved (separate investigation); voice plugin not bundled.
- Lazy private-pipeline imports in storyboard_handoff.py and production/locked_dialogue_review.py; those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled.

## Licensing

Copyright © 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 and blender.npr-scene 0.4.0 plugins. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.
