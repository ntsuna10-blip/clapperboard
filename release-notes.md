# Clapperboard 拍板 2.1.6

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.6
- Build id: 2.1.6-release-20261201m
- Binary source commit: f4fa241403f38414904baeb587662c057d25f39e
- Public source / docs commit: c99518b7df983286cf0e6d57775ac160a8533625
- ZIP asset: clapperboard-2.1.6-release-20261201m.zip (2099 members)
- ZIP bytes: 114353992
- ZIP SHA-256: db33f49cc89cb5a9b83ebb60136e560ff5550bb1512ff5af6a3212290144592e
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published (e/f/g/h, 2.1.2/i, 2.1.3/j, 2.1.4/k, 2.1.5/l). Candidate m is the 2.1.6 patch release and the only publishable build.

## What this patch release adds (v2.1.5 → v2.1.6)

| Aspect | Change in 2.1.6 |
|---|---|
| Restartable plugin recovery | Plugin staging writes now go to a temp location outside the live plugin tree; plugin operations are journaled and recovery is restartable. A kill during a live plugin temp write is fixed for the tested boundaries (restart continues/recovers instead of requiring manual conflict resolution in those cases). |
| Journal/recover v3 | The lifecycle journal/recover path is extended (v3); update metadata/manifest/rollback fixes from 2.1.4–2.1.5 are retained. |
| Smoke | Install/update/rollback smoke **67/67**; toolchain checks pass; about = 拍板 / 2.1.6 / 林宏達 / GPL-3.0; both bundled plugins installed/listed/enabled; update/rollback receipts written. |

## HOLD — accepted constraints (no crash-safe / power-loss claim)

This release improves recovery restartability for the tested boundaries, but it is **not** crash-safe and makes **no power-loss safety claim**. Remaining accepted constraints:

- Windows power-loss behaviour and filesystem directory ordering are unproven.
- Uncooperative external writers (processes or users writing outside the installer) are not handled.
- The 2.1.3 → 2.1.6 hop still uses the old installed updater for that one step.
- A fresh Install.ps1 run is outside the lifecycle journal.
- Recovery paths are exercised by synthetic tests and a stub runtime, not exhaustive real-machine crash testing.

Do not describe 2.1.6 as crash-safe or power-loss-safe.

## Voice determinism — formal acceptance (source-only, plugin NOT bundled)

The voice plugin 1.1.0 remains **source-only under plugins-work/ and is NOT bundled** in this ZIP (bundled plugins remain npr.illustration 1.2.0 and blender.npr-scene 0.4.0). Formal acceptance (development/VOICE-FORMAL-ACCEPTANCE.md):

- Formal data revision 47.
- Two same-spec formal takes produced **identical TTS (4/4)** and an identical shot plan (**378f/306f → 684f/28.5s**); both takes **verdict PASS**.
- Video bytes differ between the two takes; byte-identical video is **not** claimed.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.6-release-20261201m.zip and clapperboard-2.1.6-release-20261201m.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.6-release-20261201m.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data kept) or Uninstall.cmd --purge. Locked program files leave a retry state; run Uninstall.cmd again after closing the program.
6. Update: update.cmd <new-package-dir>; rollback: update.cmd --rollback. Metadata, manifest and bundled plugins are refreshed; data is never modified. See HOLD constraints above.

## Bundled capability plugins

- npr.illustration 1.2.0 (4 files, GPL-3.0-only) — real render PASS (deterministic 96 frames, 0.5 s, 360×640).
- blender.npr-scene 0.4.0 (5 files, GPL-3.0-only) — real Blender 5.3 render PASS (96 frames, 540×960, BT.709/tv, deterministic, 5.3–5.4 s; fail-closed without Blender).
Both are sanitized bundled copies; source-only plugin work (including voice 1.1.0) remains under plugins-work/ and is not distributed.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate m): 0 hits; private-marker gate 0 hits; both bundled plugin gates passed.
- Isolated install/update/rollback smoke: 67/67; about 2.1.6; both plugins; receipts.
- Dev-env 100-round Studio UI acceptance (2.1.4 candidate k): 100 PASS / 0 FAIL / 0 BLOCKED, 0 product and harness defects (development/ACCEPTANCE-100-v214.md).
- Voice formal reproducibility acceptance: identical TTS 4/4 and shot plan 684f/28.5s; both takes PASS; video bytes differ (not claimed identical).
- Cloud E2E: NOT verified — stored OpenAI key rejected HTTP 401; no cost.
- CREATIVE: BLOCKED (valid authorized OpenAI/Gemini key + max_cost above quoted estimate required). AUTONOMY: prepared; no schedule is enabled by this release.
- GPU/ComfyUI E2E, model download/resume, sleep-resume, long masters: NOT verified.
- Clean Windows/Sandbox, standard non-admin user, CJK/space/long paths, low disk, strict offline install: NOT verified.
- Authenticode signing: deferred; verify SHA-256. Legal sign-off for CPython/wheels/FFmpeg/bundled plugins remains a maintainer decision.

## Known limitations

- Recovery is restartable for tested boundaries only; not crash-safe or power-loss-safe.
- Lazy private-pipeline imports in storyboard_handoff.py and production/locked_dialogue_review.py; those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled.

## Licensing

Copyright © 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 and blender.npr-scene 0.4.0 plugins. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.
