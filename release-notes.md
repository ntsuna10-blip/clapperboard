# Clapperboard 拍板 2.1.4

## Release (patch release on the 2.1.x line)

- Product: Clapperboard (拍板) 2.1.4
- Build id: 2.1.4-release-20261201k
- Source commit (this repository and package base): ccf617a4f8814512918998a32e9d528af909a8f2
- ZIP asset: clapperboard-2.1.4-release-20261201k.zip (2099 members)
- ZIP bytes: 114345471
- ZIP SHA-256: 63ff20a425324abd26b9d28f4f9a5bf02005a0b466c305025c95bea2ecfbce6d
- Build receipt: build.json, version.json and MANIFEST.sha256 inside the asset
- Release date: 2026-12-01 (build date; publication date set by the maintainer)

IMPORTANT: earlier candidates must NOT be published. Candidate e (private channel label), f (F09/F10), g (I05), h (locked-file uninstall edge), 2.1.2/i (plugin bundling) and 2.1.3/j (update-metadata defects R1-R4) are superseded. Candidate k is the 2.1.4 patch release and the only publishable build.

## Source/docs update after the 2.1.4 release (8ea890b)

The binary release is unchanged: the current asset remains 2.1.4-release-20261201k (ZIP bytes/sha above). This public source tree was refreshed to host HEAD 8ea890b (d015f47 independent installer crash-window audit + 8ea890b acceptance docs).

- **v2.1.4 candidate k 100-round dev-env Studio UI acceptance: 100 PASS / 0 FAIL / 0 BLOCKED, 0 product and harness defects** (dev-env, not clean Windows; report: development/ACCEPTANCE-100-v214.md).
- Both bundled plugins verified (npr.illustration 1.2.0 real render; blender.npr-scene 0.4.0 real Blender 5.3 render).
- Update/rollback metadata R1–R4 fixed in 2.1.4 as previously documented.
- Adopted installer crash-window hardening in clapperboard.py (crash-window detection, staging marker, fail-closed) plus tests. **Crash-safety is a known HOLD/limitation, not a claim:** the independent audit says update/rollback is not yet crash-safe — there is no persistent journal/recover path, no mutual exclusion/full recovery, plugin installation is not a single transaction, and fsync ordering is incomplete. Do not describe update/rollback as crash-safe.
- CREATIVE remains BLOCKED (valid authorized key + max_cost above the quoted estimate required); AUTONOMY is prepared (the runner does not create schedules).

## What this patch release fixes (v2.1.3 → v2.1.4)

| Aspect | Fix in 2.1.4 |
|---|---|
| **R1 update metadata** | update.cmd <package> now refreshes install-root version.json and install.json fields product_version, build_id, current, previous, versions, files_verified and manifest, so About shows 2.1.4 after an update. |
| **R2 manifest coverage** | update rewrites the install-root MANIFEST.sha256 as the installed-tree manifest (not the baseline package manifest), so clapperboard.py verify covers the updated payload. Smoke evidence: manifest rows 2098 → 2316 after update. |
| **R3 bundled plugins** | the update installs newly bundled plugins and records the union in install.json bundled_plugins (both npr.illustration@1.2.0 and blender.npr-scene@0.4.0); rollback keeps both. |
| **R4 update/rollback receipts** | update writes an update receipt; rollback restores the previous version.json and MANIFEST.sha256 byte-for-byte and writes receipts/rollback-<build-id>.json (from/to/current/previous, product versions, manifest, plugin sets). |
| Failed update safety | metadata writes are transactional: a failed update leaves install.json, version.json, MANIFEST.sha256 and receipts byte-identical. |
| Smoke | isolated install/update/rollback smoke: **67/67 checks**, about = 拍板 / 2.1.4 / 林宏達 / GPL-3.0; both bundled plugins installed/listed/enabled; ten locales at 1477 keys; update refreshes metadata and manifest; rollback restores metadata/manifest; data preserved. |

Everything from 2.1.3 is included: both bundled plugins (npr.illustration 1.2.0 and blender.npr-scene 0.4.0 full-duration render), locked-file uninstall retry, I05/H10/J02 fixes, i18n 1477 keys, privacy scrub and hard private-marker gate.

**Upgrade caveat:** users on the published 2.1.3 (candidate j) must use the 2.1.3 updater for that one hop; the update-metadata fixes apply from 2.1.4 onward. Direct clean installs of 2.1.4 are unaffected.

## Install (Windows 10/11 x64, no administrator rights)

1. Download clapperboard-2.1.4-release-20261201k.zip and clapperboard-2.1.4-release-20261201k.zip.sha256 from the assets below.
2. Verify the hash in PowerShell:
       Get-FileHash .\clapperboard-2.1.4-release-20261201k.zip -Algorithm SHA256
3. Extract the ZIP anywhere and run Install.cmd. The default install root is %LOCALAPPDATA%\Clapperboard; pass a different root as the first argument.
4. Run Start.cmd from the install root. The Studio backend binds loopback only.
5. Uninstall with Uninstall.cmd (data is kept) or Uninstall.cmd --purge (also removes data). If a program file is locked, Uninstall.cmd exits non-zero with a retry state and can be run again after closing the program.
6. Update: update.cmd <new-package-dir>; rollback: update.cmd --rollback. Metadata, manifest and bundled plugins are refreshed; data is never modified by update or rollback.

## Bundled capability plugins

- npr.illustration 1.2.0 (4 files, GPL-3.0-only): installed to <root>/data/plugins/npr.illustration/versions/1.2.0; real render acceptance PASS (deterministic 96 frames, 0.5 s, 360×640).
- blender.npr-scene 0.4.0 (5 files, GPL-3.0-only): installed to <root>/data/plugins/blender.npr-scene/versions/0.4.0; real Blender 5.3 render PASS (96 frames, 540×960, BT.709/tv, deterministic, 5.3–5.4 s; fail-closed without Blender).
Both are sanitized bundled copies (public author labels, no build-machine paths) and are listed by /api/plugins after install. Source-only plugin work also remains under plugins-work/.

## Validation scope for this release

Environment label: **dev-env (not clean Windows)**. Do not upgrade this claim.

- Package exclusion scan (candidate k): 0 hits; private-marker gate 0 hits in 1969 text files; bundled plugin gates passed for both plugins.
- Isolated install/update/rollback smoke (candidate k): **67/67 checks** as described above.
- Dev-env 100-round Studio UI acceptance: **100 PASS / 0 FAIL / 0 BLOCKED, 0 product defects** (candidate i; dev-env report development/ACCEPTANCE-100-i.md). Not clean-Windows acceptance.
- v2.1.2→v2.1.3 update/rollback acceptance was 117/117 with 4 low-severity residuals R1-R4; those residuals are fixed in 2.1.4.
- Cloud E2E: NOT verified. The locally stored OpenAI key was rejected with HTTP 401 (invalid key); no request cost was incurred.
- CREATIVE/AUTONOMY: provider integration and series continuity/reuse are prepared, but CREATIVE remains BLOCKED (max_cost=0, invalid stored OpenAI key); unlock requires a valid authorized OpenAI/Gemini key plus max_cost above the quoted single-run estimate. AUTONOMY = prepared; no schedule is enabled by this release.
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
