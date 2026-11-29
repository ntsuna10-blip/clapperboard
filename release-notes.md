# Clapperboard 拍板 2.1.5

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.5
- Build id: 2.1.5-release-20261201l
- Source commit (this repository and package base): f2e39fd563b0ee80aeb39c0a7f32bcfab9f85e00
- ZIP asset: clapperboard-2.1.5-release-20261201l.zip (2099 members)
- ZIP bytes: 114352356
- ZIP SHA-256: 0eb0c1a5dc53f42ce70d2fa0e5d6364339b0a2851a30365872a60750b7ac09ae
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published (e/f/g/h, 2.1.2/i, 2.1.3/j, 2.1.4/k). Candidate l is the 2.1.5 patch release and the only publishable build.

## What this patch release adds (v2.1.4 → v2.1.5)

| Aspect | Change in 2.1.5 |
|---|---|
| Guarded update/rollback recovery | Installer now writes a persistent lifecycle journal, has a recover path, takes a kernel file lock, plans plugin lifecycle mutations before applying them, cleans orphan state and normalizes legacy installs. |
| Metadata/rollback fixes carried forward | 2.1.4 R1–R4 fixes stay in place: update refreshes root version.json/install.json metadata and rewrites root MANIFEST as the installed-tree manifest; bundled_plugins union; update receipt; rollback restores previous version.json/MANIFEST byte-for-byte and writes a rollback receipt; failed update is transactional. |
| Voice determinism (host tooling only) | VoxCPM2 1.1.0 staging and runner seeds make per-line TTS deterministic for new work. This is host tooling only: the **voice plugin is NOT bundled** in the ZIP; both bundled plugins remain npr.illustration 1.2.0 and blender.npr-scene 0.4.0. |
| Smoke / toolchain | Install/update/rollback smoke **67/67**; toolchain checks **60/60**; about = 拍板 / 2.1.5 / 林宏達 / GPL-3.0; both bundled plugins installed/listed/enabled; update/rollback receipts written. |

## HOLD — crash-safety limitations (do not claim crash-safe)

The guarded recovery above is **not** a crash-safety guarantee. Explicit HOLD limitations:

- Update/rollback is **not crash-safe or power-loss-safe**. Recovery is guarded, not transactional across power loss.
- Killing the process during a live plugin temp write may require **manual conflict resolution** on the next start.
- The 2.1.3 → 2.1.5 hop still requires the old updater for that one step (fixes apply from 2.1.4 onward).
- External writers or direct payload edits can bypass the installer and are not detected/recovered.
- Recovery paths are covered by synthetic tests and a stub runtime, not by exhaustive real-machine crash testing.

Do not describe this release as crash-safe. Crash-safety remains open work.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.5-release-20261201l.zip and clapperboard-2.1.5-release-20261201l.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.5-release-20261201l.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data is kept) or Uninstall.cmd --purge (also removes data). If a program file is locked, Uninstall.cmd exits non-zero with a retry state and can be run again after closing the program.
6. Update: update.cmd <new-package-dir>; rollback: update.cmd --rollback. Metadata, manifest and bundled plugins are refreshed; data is never modified by update or rollback. See the HOLD limitations above.

## Bundled capability plugins

- npr.illustration 1.2.0 (4 files, GPL-3.0-only) — real render PASS (deterministic 96 frames, 0.5 s, 360×640).
- blender.npr-scene 0.4.0 (5 files, GPL-3.0-only) — real Blender 5.3 render PASS (96 frames, 540×960, BT.709/tv, deterministic, 5.3–5.4 s; fail-closed without Blender).
Both are sanitized bundled copies; source-only plugin work also remains under plugins-work/ (including voice plugin work, which is **not** bundled).

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate l): 0 hits; private-marker gate 0 hits; bundled plugin gates passed for both plugins.
- Isolated install/update/rollback smoke (candidate l): **67/67 checks**; toolchain **60/60**; about 2.1.5; both plugins; receipts.
- Dev-env 100-round Studio UI acceptance (2.1.4 candidate k): 100 PASS / 0 FAIL / 0 BLOCKED, 0 product and harness defects (development/ACCEPTANCE-100-v214.md).
- Cloud E2E: NOT verified — stored OpenAI key rejected HTTP 401; no cost.
- CREATIVE: BLOCKED (needs valid authorized OpenAI/Gemini key + max_cost above the quoted single-run estimate). AUTONOMY: prepared; no schedule is enabled by this release.
- GPU/ComfyUI E2E, model download/resume, sleep-resume, long masters: NOT verified (needs physical GPU machine).
- Clean Windows/Sandbox, standard non-admin user, CJK/space/long paths, non-D drives, low disk, strict offline install: NOT verified.
- Authenticode signing: deferred; verify SHA-256. Legal redistribution sign-off for CPython/wheels/FFmpeg/bundled plugins remains a maintainer decision.

## Known limitations

- Lazy private-pipeline imports in storyboard_handoff.py and production/locked_dialogue_review.py; those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled.
- Recovery crash-safety remains HOLD as detailed above.

## Licensing

Copyright © 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 and blender.npr-scene 0.4.0 plugins. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.
