# Clapperboard 拍板 2.1.9

## Release (final convergence release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.9
- Build id: 2.1.9-release-20261201p
- Source commit: f11d62a5f00aa4d78dd64daec1efa22efd1e3b9c
- ZIP asset: clapperboard-2.1.9-release-20261201p.zip (2106 members)
- ZIP bytes: 114437212
- ZIP SHA-256: 39979ca65864d271e25c79df67ade53375559e2f5b8f4e876513d9265b461068
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published (e/f/g/h, 2.1.2/i through 2.1.8/o). Candidate p is the 2.1.9 convergence release and the only publishable build.

## What this release adds (v2.1.8 -> v2.1.9, convergence fixes)

| Area | Change in 2.1.9 |
|---|---|
| Scheduled auto-resume / stale lock (G3) | Interrupted scheduled runs can resume; stale PID locks are reclaimed. Real probe: Studio-closed kill then resume produced a master that is bit-identical to the uninterrupted reference. |
| Real local repair (G5/R3) | Real per-shot local repair for one invalid artifact instead of aborting the run; committed-tree regression evidence recorded. |
| Hardware declarations / admission (G13) | Measured resource contracts, plugin preflight and formal manifest refresh; host admission entry documented. |
| Manifest output contract | Output contract for the plugin authoring manifest is enforced and tested. |
| Plugin authoring support | Data-only creative pack and model-config provider variants; source-only plugin examples added under plugins-work/ (npr.illustration 1.2, content pack, ASR, CPU voice variant). |
| G4/G11 evidence | Operational reconciliation and evidence docs added; no new autonomous launch. |
| Retained | MAXIMUM CORE INTELLIGENCE capabilities, capability catalog + retired gate (52/10), plugin centre/effectiveness ledger, L0/L1 content packs, voice sanity gate (48k), scheduled audio contract, recovery/migration/music tooling. |
| Gates | Install/update/rollback + convergence smoke 91/91; about = 拍板 / 2.1.9 / 林宏達 / GPL-3.0; both bundled plugins; receipts. |

## Acceptance matrix (final convergence)

- A / C / E: PASS.
- D: engineering PASS, but autonomous new work remains blocked by G1/B.
- B: BLOCKED (no integrated, validated local creative runtime and no authorized provider).
- A stop-condition receipt is recorded (development/CONVERGENCE-BLOCKER-RECEIPT.md): stop non-essential development, keep the blocker receipt, do not add features to extend development. B-blocked is an authorization/integration decision, not solvable by more code.

## HOLD - crash-safety constraints (unchanged)

- Not crash-safe or power-loss-safe; Windows power-loss/directory ordering remain unproven.
- Uncooperative external writers; direct payload edits and old update.cmd can bypass the control plane (Migrate.cmd is the documented path for shipped 2.1.3/2.1.4/2.1.5 installs).
- Fresh Install.ps1 outside the lifecycle journal; recovery/migration paths covered by synthetic tests and a stub runtime.
- Do not describe 2.1.9 as crash-safe or power-loss-safe.

## Voice / master notes (retained)

- Voice plugin 1.1.1 is source-only and NOT bundled; bundled plugins remain npr.illustration 1.2.0 (4) and blender.npr-scene 0.4.0 (5).
- Old new-work masters from voice 1.0.0/1.1.0 are invalid due the 16 kHz label; 11 old masters preserved, not deleted. Valid master: b03b6f51... (10.583 s, PASS 9/9).
- Local ASR cannot transcribe voice.voxcpm2 output while approved Microsoft TTS is transcribable - separate investigation.

## Install / migrate (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.9-release-20261201p.zip and clapperboard-2.1.9-release-20261201p.zip.sha256.
2. Verify: Get-FileHash .\clapperboard-2.1.9-release-20261201p.zip -Algorithm SHA256
3. Fresh install: extract and run Install.cmd (per-user, no admin).
4. Existing shipped 2.1.3/2.1.4/2.1.5 install: run Migrate.cmd from the extracted package (journaled; --resume / --rollback-migration; receipt).
5. Run Start.cmd; update.cmd <package> / update.cmd --rollback; Uninstall.cmd keeps data (locked-file retry).

## Validation scope

Environment label: dev-env (not clean Windows). Do not upgrade this claim.

- Package exclusion scan (candidate p): 0 hits; private-marker gate 0 hits; both bundled plugin gates passed.
- Convergence smoke 91/91 including Studio-closed kill -> resume with bit-identical master; about 2.1.9; both bundled plugins; receipts.
- Retained evidence: 100/100 dev-env Studio acceptance (2.1.8 candidate o and 2.1.4 candidate k), plugin ecosystem acceptance 9 PASS/1 PARTIAL/0 FAIL, real bundled-plugin renders, migration real smoke, update/rollback acceptance 117/117 with R1-R4 fixed.
- Cloud E2E: NOT verified - stored OpenAI key rejected HTTP 401; no cost.
- CREATIVE: BLOCKED; AUTONOMY: prepared but blocked by G1/B; no schedule enabled.
- GPU/ComfyUI E2E, model download/resume, sleep-resume, long masters: NOT verified.
- Clean Windows/Sandbox, standard non-admin user, CJK/space/long paths, low disk, strict offline install: NOT verified.
- Authenticode signing: deferred; verify SHA-256. Legal sign-off for CPython/wheels/FFmpeg/bundled plugins remains a maintainer decision.

## Known limitations

- Crash-safety HOLD as above.
- Autonomous new work blocked by G1/B (local creative runtime/provider authorization).
- Lazy private-pipeline imports in storyboard_handoff.py and production/locked_dialogue_review.py; those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled.

## Licensing

Copyright (c) 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 and blender.npr-scene 0.4.0 plugins. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.
