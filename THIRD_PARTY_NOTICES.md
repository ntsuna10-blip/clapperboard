# Third-Party Notices & Attributions

This notice covers the **Clapperboard (拍板) 2.1.9 public source repository** and
the separately distributed **2.1.0 release package** (GitHub Release asset). It
states what is actually distributed where, what is obtained separately, and
which third-party terms apply.

- Original code: GNU GPL-3.0-only, Copyright © 2026 林宏達. Full text in [LICENSE](LICENSE).
- Machine-readable inventory: [THIRD_PARTY_LICENSES.json](THIRD_PARTY_LICENSES.json).
- Written offer for the binaries redistributed in the release package: [SOURCE-OFFER.md](SOURCE-OFFER.md).
- Bundled file inventory with per-file SHA-256 and source: inside the release package under runtime/manifest.json (not in this repository).

## 1. Third-party source adapted into this repository

| Component | Rights holder and source | SPDX | Where it is used here |
|---|---|---|---|
| **comfyui-auto-drama** | Copyright (c) 2026 comfyui-project contributors. Upstream: <https://github.com/qiukaihui/comfyui-auto-drama> | MIT | Failure taxonomy adapted in the app's failure-code module; the boundary-fade helper lineage in the Comfy assembly module. Verbatim notice in [LICENSES/comfyui-auto-drama-MIT.txt](LICENSES/comfyui-auto-drama-MIT.txt). |
| **ComfyUI-StoryboardEditor** | Copyright (c) 2026 joshua1688, <https://github.com/joshua1688/ComfyUI-StoryboardEditor> (adapted base fbec86406b56eb88f1db47648927bd452fc951c3) | MIT | The adapted node and browser UI are in integrations/StoryboardEditor/; their upstream LICENSE and README are kept with the files. |

MIT permits commercial use, modification and redistribution as long as the
copyright and permission notice is kept in copies or substantial portions of the
material. MIT material may be combined with GPLv3-covered code; the MIT notice
stays in force for the MIT-covered parts.

## 2. Bundled runtime — redistributed in the release package only

The release ZIP is self-contained: it ships a bundled interpreter, the pinned
Python wheels and an FFmpeg subset. This repository contains only source and
license texts. In the release package every runtime file is listed with its
SHA-256, source and license in runtime/manifest.json; license texts are in
LICENSES/ and the complete wheel license material in LICENSES/wheels/.

| Component | Rights holder and source | SPDX |
|---|---|---|
| **CPython 3.14.10 (embeddable, Windows x64)** | Python Software Foundation, <https://www.python.org/downloads/release/python-31410/> | PSF-2.0 (plus incorporated notices) |
| **Pinned Python wheels** (31 distributions) | Each upstream project; exact versions in requirements-lock.txt | mixed; per-wheel license recorded in the package runtime/manifest.json and in its LICENSES/wheels/ |
| **FFmpeg 9.0.2 build n9.0.2-49-gc179411bbb (Win64 GPL shared)** | FFmpeg contributors, <https://ffmpeg.org/legal.html>; source commit c179411bbb from <https://github.com/FFmpeg/FFmpeg>; build scripts from BtbN/FFmpeg-Builds | GPL-3.0-or-later (configured with --enable-gpl --enable-version3) |
| **SQLite** | SQLite authors, public domain, <https://www.sqlite.org/copyright.html> | Public domain (inside the bundled CPython runtime) |
| **zlib / OpenSSL / libffi / libtommath and other CPython runtime libraries** | Their respective projects, as shipped inside the official PSF archive | per upstream; see the package runtime/python/LICENSE.txt |

The FFmpeg subset is a GPLv3-or-later build. The written offer and
corresponding-source instructions are in [SOURCE-OFFER.md](SOURCE-OFFER.md).

## 3. Third-party source intentionally not in this distribution

| Component | Rights holder and source | SPDX | Status |
|---|---|---|---|
| **Models, LoRA adapters, fonts and media** | Each upstream publisher or the maintainer | per upstream | Not distributed; the user obtains and licenses them separately. |

## 4. External runtimes and services — obtained separately

| Software / service | Rights holder and terms | Role | Distributed here? |
|---|---|---|---|
| **ComfyUI** | Comfy-Org contributors, GPL-3.0-or-later, <https://github.com/Comfy-Org/ComfyUI> | External workflow server reached over local HTTP | No — installed separately by the user |
| **AI STUDIO Yoko** | Maintainer's separately installed desktop application | Optional external studio shell referenced by the maintainer's launcher | No |
| **Model weights** (for example MOSS-Image, FLUX, Qwen, VoxCPM2 and others) | Each upstream model publisher | Optional local generation and speech | No — downloaded by the user under the model's own license |
| **Fonts** (for example Microsoft JhengHei msjh.ttc) | Microsoft | Optional character-sheet rendering | No |
| **Playwright browsers** | Microsoft, Apache-2.0 for the library; browser builds carry their own terms | Optional UI checks | No — development only, not bundled |

Every optional runtime has its own participation conditions, cost model and data
terms; the GPL license of this software does not change them.

## 5. Content, characters and channel identity

Scripts, story canon, character designs, voice takes, footage, music, LoRA
adapters and channel identities are **not** part of this source distribution and
are **not** licensed by it. The maintainer's own works remain under the
maintainer's rights. The private production pipelines and canon modules are
deliberately excluded from this repository and from the release package.

## 6. Trademarks

No trademark or publicity license is granted. Product, service, channel and
character names belong to their respective rights holders.

## 7. Redistribution checklist

1. Keep LICENSE, COPYRIGHT, NOTICE, this file, THIRD_PARTY_LICENSES.json,
   SOURCE-OFFER.md and LICENSES/ with every copy you convey.
2. Keep the copyright and permission notice of MIT-covered portions.
3. State prominently that you modified the work, with a relevant date (GPLv3 section 5a).
4. Do not add restrictions on top of the GPLv3 terms.
5. The release package's FFmpeg subset is a GPLv3 build: if you convey that
   package you must also convey its Corresponding Source or the written offer
   described in SOURCE-OFFER.md.
6. Third-party weights, fonts and media you add on your own are your
   responsibility, under their own licenses.
