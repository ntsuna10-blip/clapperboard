# Clapperboard 拍板 2.1.1

## Release (patch release on the 2.1.0 line)

- Product: Clapperboard (拍板) 2.1.1
- Build id: 2.1.1-release-20261201h
- Source commit (this repository and package base): bc5f7b36de6437850acecb704734df3988f3d70b
- ZIP asset: clapperboard-2.1.1-release-20261201h.zip (2094 members)
- ZIP bytes: 114318133
- ZIP SHA-256: 4aed2d1233b50706364c6e28bb1e9750ad800b9da7603f80521667cbb857ea25
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published. Candidate e (2.1.0-release-20261201e) contained the private channel label; candidate f (…-f) had the release-blocking F09/F10 empty-first-episode defect; candidate g (…-g) had the release-blocking I05 uninstall→immediate-reinstall defect. Candidate h is the patch release that includes the fixes and is the only publishable build on the 2.1.0 line.

## What this patch release fixes (v2.1.0 → v2.1.1)

| Defect | Fix in 2.1.1 |
|---|---|
| **I05** uninstall → immediate reinstall to the same root failed (Install.cmd rc 1, missing Uninstall.cmd, install.json not written) | Installer lifecycle fix: Uninstall.cmd removes its own launcher before returning (only on rc 0, no detached timer); Uninstall.ps1 removes install.json after the other program files and removes the launcher when invoked directly; Install.ps1 collects the complete ffprobe output before taking the first line. Covered by the real installer-lifecycle regression test and the 25/25 install smoke (install → about → plugins → ten locales → uninstall keeps data → reinstall to the same root → about again → data preserved → clean uninstall). |
| **H10** unsaved single-shot draft lost on reload | Draft autosave/restore in web/studio.js. |
| **J02** duplicate CSS (P3) | web/home.css and web/studio.css deduped; no behaviour change. |
| i18n after the first-episode strings | Catalogs resynced to **1477 keys**; existing translations remapped; extract/check parity clean (ten locales). |
| v2.1.0 line F09/F10 (200 empty first-episode API rendered a read error) | Already fixed before candidate g; included in this 2.1.1 lineage. |

Product version identity is now **2.1.1** in /api/about, install/update receipts, version.json and production/release.json. Display name 拍板, author 林宏達 and license GPL-3.0 are unchanged.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.1-release-20261201h.zip and clapperboard-2.1.1-release-20261201h.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.1-release-20261201h.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data is kept) or Uninstall.cmd --purge (also removes data). Immediate reinstall to the same root is supported (I05 regression covered).
6. Upgrade: run update.cmd <new-package-dir>; rollback: update.cmd --rollback. Data is not touched.

## Bundled capability plugin: npr.illustration 1.2.0

The ZIP ships the sanitized npr.illustration 1.2.0 capability adapter in the payload (4 files, 23,241 B; payload 213 files total). Install.cmd bootstraps it into <root>/data/plugins/npr.illustration/versions/1.2.0 and records install.json bundled_plugins = npr.illustration@1.2.0; update/rollback re-run the bootstrap idempotently. Only 1.2.0 is bundled. The plugin is GPL-3.0-only with a sanitized public author label. blender.npr-scene remains source-only plugin work and is not distributed.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate h): **0 hits**, 27 allowlisted, **70/70 integrity checks**, private-marker gate 0 hits in 1964 text files; bundled plugin gate passed.
- Isolated install smoke (candidate h): **25/25 checks**, including the I05 uninstall→reinstall regression; /api/about = 拍板 / 2.1.1 / 林宏達 / GPL-3.0; /api/plugins lists npr.illustration 1.2.0; ten locales at 1477 keys; data preserved across uninstall/reinstall; no writes outside install root and data directory.
- Dev-env 100-round Studio UI smoke: the fixed harness reported **97/100 earlier** on the candidate-g lineage; the three product FAILs (I05, H10, J02) are fixed in 2.1.1 and **focused reruns on candidate h all PASS** (I05 uninstall→immediate reinstall, H10 draft survives reload/clears after save, J02 CSS duplicate bodies). A full 100-round rerun on h is in progress. Do not claim a clean 100/100 or clean-Windows pass.
- Cloud E2E: NOT verified. The locally stored OpenAI key was rejected with HTTP 401 (invalid key); no request cost was incurred.
- CREATIVE/AUTONOMY: BLOCKED pending a valid authorized creative model source. No production local text-model runtime is authorized.
- GPU/ComfyUI end-to-end generation, model/LoRA download and resume, sleep/resume continuation and long scheduled masters: NOT verified (needs a physical GPU machine).
- Clean Windows (Windows Sandbox / standard non-admin user), CJK/space/long install paths, non-D drives, low disk space and strict offline install: NOT verified.
- Authenticode signing: deferred; the ZIP is unsigned and SmartScreen may warn. Verify the SHA-256.
- Legal: redistribution sign-off for CPython, the pinned wheels, the FFmpeg GPLv3 build and the bundled GPL-3.0-only plugin is a maintainer decision; the written offer and license texts are included.

## Known limitations

- Two modules keep lazy imports of private production pipelines (storyboard_handoff.py, production/locked_dialogue_review.py); those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled; generation features stay unavailable until the user supplies them.
- The public source repository is the application Corresponding Source; the bundled runtime binaries are in this ZIP under their own licenses (see THIRD_PARTY_NOTICES.md and SOURCE-OFFER.md).

## Licensing

Copyright © 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 plugin. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.

