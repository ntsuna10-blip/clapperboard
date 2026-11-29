# Clapperboard 拍板 2.1.3

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.3
- Build id: 2.1.3-release-20261201j
- Source commit (this repository and package base): f54754160fbfbe3853017c80ac5dfad536ac05de
- ZIP asset: clapperboard-2.1.3-release-20261201j.zip (2099 members)
- ZIP bytes: 114342316
- ZIP SHA-256: 093a60776fa7f8eb0c8ff095864bb2d67d9b00b48c694fdab79f377e2d73c7eb
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published. Candidate e (private channel label), f (F09/F10 defect), g (I05 reinstall defect), h (locked-file uninstall edge) and i (2.1.2, superseded for plugin bundling) are not the publication build. Candidate j is the 2.1.3 patch release and the only publishable build.

## Source-only docs update after the 2.1.3 release (fefc8a8)

The binary release is unchanged: the current asset remains 2.1.3-release-20261201j (ZIP bytes/sha above). This refresh only adds the v2.1.3 acceptance evidence documents:

- Bundled plugin real-render acceptance (docs/BUNDLED-PLUGIN-ACCEPTANCE.md): npr.illustration 1.2.0 real render PASS (deterministic 96 frames, 0.5 s, 360x640); blender.npr-scene 0.4.0 real Blender 5.3 render PASS (96 frames, 540x960, BT.709/tv, deterministic, 5.3–5.4 s; fail-closed without Blender).
- Update/rollback acceptance (docs/UPDATE-ROLLBACK-ACCEPTANCE.md): v2.1.2 → v2.1.3 UPDATE/ROLLBACK PASS 117/117 with 4 low-severity residuals — R1 update metadata product_version/build_id not refreshed; R2 root MANIFEST not replaced so verify covers the baseline only; R3 install.json bundled_plugins missing the newly installed blender entry; R4 rollback writes no receipt.

## What this patch release changes (v2.1.2 → v2.1.3)

| Aspect | Change in 2.1.3 |
|---|---|
| **Bundled plugins** | The ZIP now bundles **two** sanitized capability plugins in the payload: npr.illustration 1.2.0 (4 files) and **blender.npr-scene 0.4.0 (5 files)**, 218 payload files total (209 selected + 4 + 5). Install.cmd verifies the tree and bootstraps both with clapperboard.py bootstrap-plugins into <root>/data/plugins; update/rollback re-run the bootstrap idempotently. Only the bundled versions are shipped. |
| **blender.npr-scene 0.4.0** | Full shot-duration render fix (e324f27/77d9818; source-only work previously, now bundled as a plugin). Controlled A/B freeze_ratio 0.7902 → 0.0522; new take master 143f42ad… (41.5 s, 9/9 verdict). GPL-3.0-only with a sanitized public author label. |
| Prior 2.1.x content | Included and intact: I05 uninstall→reinstall, locked-file uninstall retry, H10 draft autosave/restore, J02 CSS dedupe, i18n resync to **1477 keys**, privacy scrub and hard private-marker gate; 100/100 dev-env acceptance (candidate i), series continuity/reuse tooling and prepared daily production are in the public source. |
| Daily production (prepared) | tools/daily_production.py, tools/Daily-Production.cmd and tools/Register-DailyProductionTask.ps1 are documented in development/DAILY-PRODUCTION-TASK.md. **No Windows scheduled task is created or enabled by this release**; enabling is an operator action. |

Product version identity is **2.1.3** in /api/about, install/update receipts, version.json and production/release.json. Display name 拍板, author 林宏達 and license GPL-3.0 are unchanged.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.3-release-20261201j.zip and clapperboard-2.1.3-release-20261201j.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.3-release-20261201j.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data is kept) or Uninstall.cmd --purge (also removes data). If a program file is locked, Uninstall.cmd exits non-zero with a retry state and can be run again after closing the program.
6. Upgrade: run update.cmd <new-package-dir>; rollback: update.cmd --rollback. Data is not touched.

## Bundled capability plugins

- **npr.illustration 1.2.0** (4 files, GPL-3.0-only): installed to <root>/data/plugins/npr.illustration/versions/1.2.0.
- **blender.npr-scene 0.4.0** (5 files, GPL-3.0-only): installed to <root>/data/plugins/blender.npr-scene/versions/0.4.0; full shot-duration render fix.
Both are sanitized bundled copies (public author labels, no build-machine paths) and are listed by /api/plugins after install. The source-only plugin work also remains in the public repository under plugins-work/.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate j): **0 hits**, private-marker gate 0 hits; bundled plugin gates passed for both plugins.
- Isolated install smoke (candidate j): **28/28 checks**. /api/about = 拍板 / 2.1.3 / 林宏達 / GPL-3.0; /api/plugins lists **both** npr.illustration 1.2.0 and blender.npr-scene 0.4.0 enabled; ten locales at 1477 keys; locked-file uninstall retry; reinstall restores both plugins; data preserved; no writes outside install root and data directory.
- Dev-env 100-round Studio UI acceptance: **100 PASS / 0 FAIL / 0 BLOCKED, 0 product defects** (candidate i, dev-env; report development/ACCEPTANCE-100-i.md). Not clean-Windows acceptance.
- Cloud E2E: NOT verified. The locally stored OpenAI key was rejected with HTTP 401 (invalid key); no request cost was incurred.
- CREATIVE/AUTONOMY: provider integration and series continuity/reuse are prepared, but CREATIVE remains **BLOCKED** (max_cost=0, invalid stored OpenAI key); unlock requires a valid authorized OpenAI/Gemini key plus max_cost above the quoted single-run estimate. AUTONOMY = prepared; no schedule is enabled by this release.
- GPU/ComfyUI end-to-end generation, model/LoRA download and resume, sleep/resume continuation and long scheduled masters: NOT verified (needs a physical GPU machine).
- Clean Windows (Windows Sandbox / standard non-admin user), CJK/space/long install paths, non-D drives, low disk space and strict offline install: NOT verified.
- Authenticode signing: deferred; the ZIP is unsigned and SmartScreen may warn. Verify the SHA-256.
- Legal: redistribution sign-off for CPython, the pinned wheels, the FFmpeg GPLv3 build and both bundled GPL-3.0-only plugins is a maintainer decision; the written offer and license texts are included.

## Known limitations

- Two modules keep lazy imports of private production pipelines (storyboard_handoff.py, production/locked_dialogue_review.py); those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled; generation features stay unavailable until the user supplies them.
- The public source repository is the application Corresponding Source; the bundled runtime binaries and plugins are in this ZIP under their own licenses (see THIRD_PARTY_NOTICES.md and SOURCE-OFFER.md).

## Licensing

Copyright © 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 and blender.npr-scene 0.4.0 plugins. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.
