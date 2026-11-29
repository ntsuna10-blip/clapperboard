# Clapperboard 拍板 2.1.2

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.2
- Build id: 2.1.2-release-20261201i
- Source commit (this repository and package base): d5ad780ca2e8319a2f128c17b43c6950ee0cc3c5
- ZIP asset: clapperboard-2.1.2-release-20261201i.zip (2094 members)
- ZIP bytes: 114320354
- ZIP SHA-256: ed588124fb2c7951df5966d91765fd6239107415197a8e4749fa5d8db9f6dc55
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published. Candidate e (2.1.0-release-20261201e) contained the private channel label; candidate f (…-f) had the release-blocking F09/F10 empty-first-episode defect; candidate g (…-g) had the release-blocking I05 uninstall→immediate-reinstall defect; candidate h (2.1.1-release-20261201h) is **superseded by this release for the locked-file uninstall edge case**. Candidate i is the only publishable build.

## Source-only update after the 2.1.2 release (series continuity/reuse, 6817cac)

The binary release is unchanged: the current release asset remains 2.1.2-release-20261201i (built from d5ad780). This public source tree was refreshed to host HEAD 6817cac (code dd47ae6 + docs 6817cac).

- tools/series_state.py adds deterministic series state: anti-formula gates on 3-gram similarity, title repetition and structural repetition; continuity warnings for cast/props; reuse of the prior work's style profile and voice. The intent is that each work becomes the basis of the next.
- tools/new_work_production.py wiring: --series/--state-root/--reuse-from/--allow-similar/--similarity-threshold/--allow-new-character.
- Verified in the evidence report: duplicate story exits 2 (title_repeat + similarity 1.0 + structure), a distinct story passes (similarity 0.0197), structural repeat is blocked, --allow-similar override is recorded, and reuse of the prior style sha b5594c83 matches the staged director_plan/creative_binding; 39 focused tests passed.
- No app payload, schedule, or release change. Evidence: development/SERIES-CONTINUITY-EVIDENCE.md.

## Source-only update after the 2.1.2 release (creative-provider integration, d8f9aa5)

The binary release is unchanged: the current release asset remains 2.1.2-release-20261201i (ZIP bytes/sha above, built from d5ad780). This public source tree was refreshed to host HEAD d8f9aa5 (commits faf4b05 + d8f9aa5).

- Creative text generation now has a prepared provider path: tools/new_work_production.py --generate-provider openai|gemini reuses the existing Studio provider settings / WritingAssistance; tools/daily_production.py is a prepared daily runner. No Windows scheduled task is created or enabled.
- Prepared daily runner command (documented, not scheduled):
      python tools/daily_production.py --run-root <daily-run-dir>
      python tools/daily_production.py --provider gemini --run-root R --provider-db DB
- Current dry-run status is honestly CREATIVE_BLOCKED: provider max_cost is 0 and the locally stored OpenAI key is invalid (HTTP 401); no request cost was incurred and no schedule was created.
- Unlock conditions: a valid, authorized OpenAI or Gemini key plus max_cost set above the quoted single-run estimate; CREATIVE is prepared but still blocked, AUTONOMY is prepared (the runner does not create schedules).
- Evidence: development/CREATIVE-PROVIDER-EVIDENCE.md; focused tests for the provider path pass.

## Source-only update after the 2.1.2 release (public source 33613d3)

The binary release is unchanged: the current release asset remains 2.1.2-release-20261201i (ZIP bytes/sha above, built from d5ad780). This public source tree was refreshed to host HEAD 33613d3, which adds only source/docs/tests:

- candidate i 100-round dev-env Studio UI acceptance: 100 PASS / 0 FAIL / 0 BLOCKED, 0 product defects (dev-env, not clean Windows; report: development/ACCEPTANCE-100-i.md).
- blender.npr-scene 0.4.0 (source-only; not in the app payload): full shot-duration render fix in e324f27/77d9818. Controlled A/B: freeze_ratio 0.7902 → 0.0522; new take master 143f42ad… (41.5 s, 9/9 verdict). The plugin remains source-only plugin work under plugins-work/ and is not distributed in the release ZIP.
- Acceptance harness fixes (799e2a2/639028d/33613d3) are included as public dev tooling under tools/acceptance_smoke.py and tests/.

## What this patch release fixes (v2.1.1 → v2.1.2)

| Aspect | Fix in 2.1.2 |
|---|---|
| **Locked program file during uninstall** | Uninstall.ps1 now removes install\ and install.json **last** (install\Uninstall.ps1 as the very last file). If any file cannot be removed (for example the Studio backend is still running from this root), the script exits non-zero and keeps install\Uninstall.ps1, install.json and the launcher so Uninstall.cmd can simply be retried after the lock is released; the final-state delete itself is retryable (the script restores the retry script if needed). Receipt adds retry_needed, retry_hint and backend; launcher_removal reports kept-for-retry. |
| Recorded backend | A Studio backend recorded in logs\studio.json is stopped before the runtime is touched: bounded (20 s), only when the process path is inside the install root. An unrecognised process from the root stops the uninstall before anything is deleted, with a retry instruction. Foreign pids outside the root are untouched. |
| Regression coverage | Installer lifecycle regression tests extended to 8 real Install.cmd/Uninstall.cmd cases (fresh install, uninstall launcher timing, direct PowerShell uninstall, purge, uninstall→reinstall, **locked-file retry → reinstall**, recorded-backend stop, foreign-pid safety). Install smoke extended with the real locked-file → retry → reinstall flow: **27/27 checks passed**. |
| Everything from 2.1.1 | Included and intact: I05 uninstall→immediate-reinstall fix, H10 single-shot draft autosave/restore, J02 CSS dedupe, i18n resync to **1477 keys**, bundled npr.illustration 1.2.0, privacy scrub and hard private-marker gate. |

Product version identity is **2.1.2** in /api/about, install/update receipts, version.json and production/release.json. Display name 拍板, author 林宏達 and license GPL-3.0 are unchanged.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.2-release-20261201i.zip and clapperboard-2.1.2-release-20261201i.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.2-release-20261201i.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data is kept) or Uninstall.cmd --purge (also removes data). If a program file is locked (for example the Studio backend is still running), Uninstall.cmd exits non-zero, keeps its retry state and can be run again after closing the program; immediate reinstall to the same root is supported.
6. Upgrade: run update.cmd <new-package-dir>; rollback: update.cmd --rollback. Data is not touched.

## Bundled capability plugin: npr.illustration 1.2.0

The ZIP ships the sanitized npr.illustration 1.2.0 capability adapter in the payload (4 files, 23,241 B; payload 213 files total). Install.cmd bootstraps it into <root>/data/plugins/npr.illustration/versions/1.2.0 and records install.json bundled_plugins = npr.illustration@1.2.0; update/rollback re-run the bootstrap idempotently. Only 1.2.0 is bundled. The plugin is GPL-3.0-only with a sanitized public author label. blender.npr-scene remains source-only plugin work and is not distributed.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate i): **0 hits**, 27 allowlisted, **70/70 integrity checks**, private-marker gate 0 hits in 1964 text files; bundled plugin gate passed.
- Isolated install smoke (candidate i): **27/27 checks**, including the locked-file uninstall → retry → reinstall regression and the recorded-backend stop; /api/about = 拍板 / 2.1.2 / 林宏達 / GPL-3.0; /api/plugins lists npr.illustration 1.2.0; ten locales at 1477 keys; data preserved across uninstall/retry/reinstall; no writes outside install root and data directory.
- Dev-env 100-round Studio UI smoke: the fixed harness reported **97/100 earlier** (dev-env); the focused candidate-i rerun was **in progress** at release preparation. Do not claim a clean 100/100 or clean-Windows pass.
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
