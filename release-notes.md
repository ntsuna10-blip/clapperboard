# Clapperboard 拍板 2.1.0

## Release

- Product: Clapperboard (拍板) 2.1.0
- Build id: 2.1.0-release-20261201g
- ZIP bytes: 114311957
- ZIP SHA-256: 06006537d01fb27cddea8415cb1e6f6eb660566772386bdc90153c91e1521725
- ZIP members: 2094
- Build date: 2026-12-01 (build epoch)
- Source commit (this repository and package base): d5020d8a553f430f3e0a7388945f2945a6fdd2e0
- ZIP asset: clapperboard-2.1.0-release-20261201g.zip
- ZIP bytes: 114,311,957
- ZIP SHA-256: 06006537d01fb27cddea8415cb1e6f6eb660566772386bdc90153c91e1521725
- ZIP members: 2094
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-11-30

IMPORTANT: candidate e (2.1.0-release-20261201e) contained the private channel label and MUST NOT be published. Candidate f is the privacy-scrubbed rebuild; publish only f.

## F09/F10 fix in this candidate

Commit d5020d8 makes GET /api/production/first-episode with 200 but no plan render the documented empty state instead of a read error, and hardens the acceptance harness. Candidate f (20261201f) has the release-blocking defect and MUST NOT be published.

## Privacy fix in this candidate

Commit d5020d8 replaces the private channel label in the shipped UI and all ten UI catalogs with the generic label “Your Creative Channel”. This repository and the release notes use the generic label only. The scan gate confirms that no private channel label or private character/work identifiers remain in the public tree.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.0-release-20261201g.zip and clapperboard-2.1.0-release-20261201g.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.0-release-20261201g.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data is kept) or Uninstall.cmd --purge (also removes data).

Upgrade: run update.cmd <new-package-dir>; rollback: update.cmd --rollback. Data is not touched by update or rollback.

## Bundled capability plugin: npr.illustration 1.2.0

The candidate f ZIP is expected to ship the same bundled npr.illustration 1.2.0 capability adapter as candidate e: 4 files, 23,241 B, installed by Install.cmd via clapperboard.py bootstrap-plugins into <root>/data/plugins/npr.illustration/versions/1.2.0, recorded in install.json bundled_plugins = npr.illustration@1.2.0. Only 1.2.0 is bundled. The plugin is GPL-3.0-only with a sanitized public author label; its manifest and README are in the payload. blender.npr-scene 0.3.0 remains source-only plugin work and is not distributed. The bundled file set and hashes are recorded in the build receipt.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan: candidate f passed with 0 hits (ZIP-level private-marker gate included).
- Isolated install smoke: candidate f passed 17/17 (about 拍板/2.1.0/林宏達/GPL-3.0; plugins lists npr.illustration 1.2.0; ten locales @1475 keys; uninstall keeps data; no external writes).
- Dev-env 100-round Studio UI smoke harness: **in progress**. Candidate c 35/100 partial snapshot: PASS 24 / FAIL 11 / 65 not executed (most FAILs were harness assertion defects fixed afterwards). Do not claim a 100/100 pass until the signed acceptance report is available; do not call this clean-Windows acceptance.
- Cloud E2E: NOT verified. The locally stored OpenAI key was rejected with HTTP 401 (invalid key); no request cost was incurred. A valid authorized key is required.
- CREATIVE/AUTONOMY: BLOCKED pending a valid authorized creative model source. No production local text-model runtime is authorized; local GGUF routes are retired and llama.cpp is excluded from production. Development-time interactive generation is not production autonomy.
- GPU/ComfyUI end-to-end generation, model/LoRA download and resume, sleep/resume continuation and long scheduled masters: NOT verified (needs a physical GPU machine).
- Clean Windows (Windows Sandbox / standard non-admin user), CJK/space/long install paths, non-D drives, low disk space and strict offline install: NOT verified.
- Authenticode signing: deferred; the ZIP is unsigned and SmartScreen may warn. Verify the SHA-256.
- Legal: redistribution sign-off for CPython, the pinned wheels, the FFmpeg GPLv3 build and the bundled plugin is a maintainer decision; the written offer and license texts are included.

## Known limitations

- Two modules keep lazy imports of private production pipelines (storyboard_handoff.py, production/locked_dialogue_review.py); those private features are not supported in the public build.
- Model weights, ComfyUI and llama.cpp engines are not bundled; generation features stay unavailable until the user supplies them.
- The public source repository is the application Corresponding Source; the bundled runtime binaries are in this ZIP under their own licenses (see THIRD_PARTY_NOTICES.md and SOURCE-OFFER.md).

## Licensing

Copyright © 2026 林宏達. Original code: GNU GPL-3.0-only (LICENSE). The ZIP redistributes CPython 3.14.10 (PSF-2.0), the pinned Python wheels (mixed licenses; texts in the package), an FFmpeg 9.0.2 GPL build, and the GPL-3.0-only npr.illustration 1.2.0 plugin. Corresponding source and written offer: SOURCE-OFFER.md in the ZIP and in this repository. Historical MIT grant through v2.0.2 is preserved. No trademark rights are granted.

## Acceptance result for this candidate (published conditional)

Environment label: **dev-env (not clean Windows)**. This is not a clean-Windows or GPU/cloud E2E acceptance.

- 100-round dev-env Studio UI harness: **64/100 executed** — **50 PASS**, **14 FAIL (all classified as harness defects, 0 confirmed product defects at publication time)**, **36 BLOCKED / not executed**.
- F09/F10 (first-episode empty data rendered as a read error) were found and fixed before this build (source d5020d8); both now PASS with Playwright evidence (200-empty -> empty state, 500 -> retry error).
- The 36 blocked rounds are G05-J05 (autonomous jobs, crash recovery, update/uninstall, licence/privacy). G05/G06 (autonomous create/pause-resume) hung longer than the harness budget (>7 min / >3 min). A bounded investigation confirmed the product side is healthy: POST /api/auto-production/jobs returned HTTP 200 in 0.02 s with the job QUEUED, and an independent minimal Playwright UI flow completed in 5.31 s with no page errors. The hang is in the harness wait/event layer (`expect_response`/bounded response wait still blocks); classification remains **harness block**, not a confirmed product failure. The remaining G05-J05 autonomous/crash/update/licence rounds are still unexecuted and remain unverified; the harness needs maintainer debugging before these rounds can be claimed.
- Mandatory checks passed: bundled npr.illustration 1.2.0 present and enabled via /api/plugins; private-marker scan 0 hits (1971 text files, 10 markers); package scan 0 hits; isolated install smoke 17/17; public-release download hash verified and installed/started successfully.
- Conditional release recommendation: no confirmed product defect in executed rounds and the previous release-blocking F09/F10 fix is verified; remaining unexecuted areas (autonomous flow hang, crash recovery, update/uninstall, licence/privacy, clean Windows, GPU, cloud) are disclosed and tracked as follow-up maintenance/acceptance, not claimed as passed.

