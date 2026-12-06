# Third-party code, runtimes and release audit

Audit date 2026-12-05. Current checkout HEAD `e8d84bec50e17a8dc8706ecc7ac5421b9fe1f616`. The withdrawn public source was a different tree. Its local backup is `runs/public-withdrawal/repo-mirror.git`, with public main at `8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`. The archived published-release metadata and ZIPs are in `runs/public-withdrawal/releases/`. A local LS5-built historical candidate is identified below. Upstream repository links are recorded from local evidence. No live GitHub queries were used.

The local score adapter added in `7b93ead` invokes the externally installed
ACE-Step 1.5 CLI in `runtime/ace-step-1.5`. Its deployment receipt records
tag `v0.1.8` at `dce621408bee8c31b4fcf4811682eb9359e1bc94`. The local
LICENSE credits ACEStep (2026) under MIT. The adapter uses the runtime's
Python and its own site-packages. Their component licenses apply separately.
The weight files and their provenance are listed in [models.md](models.md).

## What did the historical public distributions contain?

| Evidence | Direct result |
|---|---|
| `v2.4.3/clapperboard-core-2.4.3-20261130.zip` | 1,328,266 bytes. SHA-256 `fce9e2c733b70a9fea8f6ab06e2b697a3e60c0c059ee0669313227c1f09e993f` matches archived `release.json` (download count 4 at capture). Manifest build `2.4.3-release-20261201x` claims `860cb212d57b3ec86bb2f73de6b758007ee1b62d`, which is absent from the local mirror. Tag peels to `86cf74fe9675110982cd7cda956e217382184b56`. All declared member digests and sizes match except the manifest's own stale self-entry. |
| `v2.4.4/clapperboard-core-2.4.4-20261201.zip` | 1,328,171 bytes. SHA-256 `91d5395481c0e5359202cd17a3595408cb5990198c9427edb3c523b34d5358f7` matches archived `release.json` (download count 2 at capture). Build `2.4.4-release-20261201`, source `8ebd732`, matches peeled tag and public main. All 235 listed payload digests and sizes match. The 236th ZIP member is the manifest itself. |

Each public core ZIP has 236 regular members, consisting of 154 Python files, 37 JSON files, 28 JS files, 5 CSS files, 3 PowerShell scripts, 3 CMD scripts, 2 HTML files, 2 TXT requirements files, 1 Markdown file and 1 MJS file. Both have 226 files under `app/`, four under `agent-tools/`, and a single `plugins/index.json`. There are no executables, DLLs, wheel archives, nested runtime files, weights, font files, packaged plugin implementations, or copies of the GPL text, MIT notice, `NOTICE`, `LICENSES/` or `SOURCE-OFFER.md`. Both package manifests state no third-party bundling. That is accurate for runtime binaries. The MIT-source lineage described below qualifies the statement for bundled code.

`CORE-INSTALL.ps1` declares official CPython 3.14.10 Windows x64 installer and standalone archive URLs (lines 19–20), obtains Python after user consent when necessary, and installs the pinned Python packages from `app/requirements-lock.txt` with pip (line 245). The four app-facing requirements are MCP, Pydantic, Pillow and Windows-only pywin32. The plugin index points at public main and declares GPL-3.0-only for `npr.illustration@1.2.0`, `blender.npr-scene@0.4.0`, `voice.voxcpm2@1.1.1` and `minimax-h3-motion@0.3.0`. These versions and SPDX fields are index claims. Plugin source trees are present in the historical mirror, while both core ZIPs include just the index. The MiniMax entry is a workflow template and its index grant does not license third-party engines or weights. [CPython 3.14.10 release record](https://www.python.org/downloads/release/python-31410/)

| Component | Provenance, inclusion, and adaptation |
|---|---|
| comfyui-auto-drama | Historical `THIRD_PARTY_NOTICES.md` and `LICENSES/comfyui-auto-drama-MIT.txt` attribute the MIT code to the 2026 comfyui-project contributors and name the upstream. Commit/version unrecorded in those notices. Identified edits concern the failure taxonomy (`production/failure_codes.py`) and an FFmpeg boundary-fade helper (`production/assemble_comfy.py`, line 65 documents the lineage). Both files in each core ZIP match the tagged mirror files after CRLF normalization. Their raw member SHA-256 values are `aaa1a79d934e4145482185facc9e7b2b45206a22583022ac3361e1c907224ca9` and `34c350704cc02eb2c4441b137319753abe8875ed41c68683503c52233d353a4a` respectively. The mirror holds the full MIT copyright and permission notice. The ZIPs omit that notice. Retain it with any copies of these modules. The taxonomy's source header describes an original implementation, so its precise upstream code overlap remains unverified. [Recorded upstream](https://github.com/qiukaihui/comfyui-auto-drama) |
| ComfyUI-StoryboardEditor | MIT, copyright 2026 joshua1688 per the historical mirror, with upstream base `fbec86406b56eb88f1db47648927bd452fc951c3`. The public source tree carries a full `integrations/StoryboardEditor/LICENSE` and eight integration files in total. Its README documents changes to import LS4 review ZIPs while retaining original PNG and shot provenance, create independent review copies, provide shot editing, and download PNG from the browser. Core ZIPs contain an app-level handoff module but omit the integration tree. The historical notice's scope changes between repo and particular package so use physical file inventories when documenting distribution. [Recorded upstream](https://github.com/joshua1688/ComfyUI-StoryboardEditor/tree/fbec86406b56eb88f1db47648927bd452fc951c3) |

Outside the two archived releases, `v2.1.0:RELEASE-EVIDENCE.md` identifies a bundled candidate. The file `D:/LS5/.local/acceptance-100/g/candidate/clapperboard-2.1.0-release-20261201g.zip` matches its 114,311,957 bytes, 2,094 members and SHA-256 `06006537d01fb27cddea8415cb1e6f6eb660566772386bdc90153c91e1521725`. Its contents include a written source offer, 39 files at `LICENSES/wheels/`, and a runtime manifest for 31 unpacked Python distributions, shared FFmpeg and 36 files of PSF's CPython 3.14.10 Windows x64 embeddable archive (PSF-2.0 plus incorporated notices). The packager removed `python*._pth` to resolve the bundled site-packages. Candidate v2.1.0 FFmpeg executable hashes match the current local pair below. The runtime manifest mislabels its wheel `name` and sometimes its `license_dir` as `RECORD` or a Pillow SBOM basename. Actual `.dist-info/METADATA` and the archive's wheel notice directories take precedence. `refs/heads/main:RELEASE-EVIDENCE.md` also identifies a 2.1.9 candidate `2.1.9-release-20261201p`, 2,106 members and SHA-256 `39979ca65864d271e25c79df67ade53375559e2f5b8f4e876513d9265b461068`. The local verification ZIP `D:/LS5/.local/release-verify-219/clapperboard-2.1.9-release-20261201p.zip` matches that digest and the recorded length of 114,437,212 bytes. Its runtime manifest carries the same CPython and 31-wheel counts, and both FFmpeg executable digests match the local and v2.1.0g builds. It also holds 39 wheel license files, the source offer and the MIT notice alongside both auto-drama lineage files. The ZIP lacks the StoryboardEditor integration.

The maintainer and withdrawal receipt confirm that 2.1.x packages conveyed FFmpeg binaries. The written offer remains in force until at least November 2029, with the corresponding FFmpeg source archive under `runs/public-withdrawal/source-offer/`. The two local candidate checks establish their contents and hashes. Requests for a particular conveyed build can be matched to the offer by package build ID. The separately backed-up release ZIPs and download counts above are for v2.4.3 and v2.4.4. Check the exact build, patches, build/packaging scripts and linked third-party code before relying on a generic upstream URL to satisfy a historic source commitment. For a network distribution use the applicable GPLv3 §6 method, including equivalent access and clear directions under §6(d). [GNU GPL v3, sections 4–6](https://www.gnu.org/licenses/gpl-3.0.html) · [FFmpeg distribution guidance](https://ffmpeg.org/legal.html)

All current runtime and installed dependency rows below are classified **external**. The similarly named historical bundles and MIT code adaptations belong to their recorded release scope.

## Which third-party components does the present private checkout use?

The current package manifest `pyproject.toml` declares Python `>=3.10`, `dependencies = []`, and `setuptools>=77` for SPDX license metadata at build time. It packages the `clapperboard` modules and `deepseek_models.json` with license and attribution records. The earlier audit baseline also packaged four Studio PNGs. Their current status is external, with the source distribution excluding their directory as well. Optional render workers import packages from separately provisioned environments. The checkout file list and ignore rules exclude `runtime/`, `.venv/`, `.refs/`, and almost all `runs/`; `runs/convergence/matrix.json` is a tracked exception. The Dimension Zero requirement file independently declares NumPy `>=1.26`, Pillow `>=10`, opencv-python `>=4.9`, and imageio-ffmpeg `>=0.5`; the installed versions are recorded below. `works/dimension_zero/SOURCE.json` marks its source as user-commissioned and private. The old public mirrors and both core archives have no `works/dimension_zero/` tree. A future bare Git snapshot of the current checkout would include it, and its original-source scope requires its own review.

| Runtime or source | Direct local evidence, use and local modifications |
|---|---|
| FFmpeg/ffprobe, repo-local | `runtime/ffmpeg/bin` reports `n9.0.2-49-gc179411bbb-20261111` (GCC 16.2.0, Win64, shared MinGW build), configured with `--enable-gpl --enable-version3 --enable-shared --disable-static --enable-libx264 --enable-libx265` and with no `--enable-nonfree`. `ffmpeg -L` explicitly states GPL-3.0-or-later. Seven shared DLLs and `runtime/ffmpeg/LICENSE.txt` accompany the two executables. The public mirror names FFmpeg commit `c179411bbb`, BtbN build scripts and build family `win64-gpl-shared-9.0`. No original build-archive digest, exact build-recipe revision or patch inventory was verified. The current CLI resolves this separately installed binary or `CLAPPERBOARD_FFMPEG_DIR`, then invokes it for encoding, probing, edits and QC. No local FFmpeg source edits were evidenced. Executable SHA-256 `a62a3777c700f4a777d3cc0c234f71daf85aedbd7def5f354744ac23f6485a8a` and `432ecbbad1a915bce40854a1b7e5dcc9852843a3cd456223ff53d5a391af3a89`. [FFmpeg license](https://ffmpeg.org/legal.html) |
| FFmpeg in imageio-ffmpeg | Local venv wheel `imageio-ffmpeg 0.8.2` declares BSD-2-Clause for the wrapper. Its `binaries/ffmpeg-win-x86_64-v9.0.2.exe` reports `9.0.2-essentials_build-www.gyan.dev`, GCC 16.2.0 MSYS2, `--enable-gpl --enable-version3 --enable-static`, x264/x265 and GPL-3.0-or-later from `-L`. SHA-256 `3256173f3f8bffd7df12227c68adf68025edb1832273a9530688a7bb1ed8edec`. `works/dimension_zero/production.py` uses the wrapper to select an executable; selection may be overridden by its environment. No local binary/source modifications were evidenced. [Gyan FFmpeg Windows builds](https://www.gyan.dev/ffmpeg/builds/) · [Wrapper upstream](https://github.com/imageio/imageio-ffmpeg) |
| OpenCV wheel media library | `opencv-python 5.1.0.95` has separate `cv2/opencv_videoio_ffmpeg510_64.dll` (41,171,968 bytes). The installed `cv2/LICENSE-3RD-PARTY.txt:243` identifies a redistributed FFmpeg library and gives LGPL 2.1 text; the wheel's `METADATA` records Apache 2.0 for opencv-python. Dimension Zero uses OpenCV for image/terrain/postprocessing. Exact DLL source revision and configure flags unverified. [Wheel upstream](https://github.com/opencv/opencv-python) |
| Blender | Installed Windows Blender `5.3.0`, `blender-v5.3-release`, commit `02f0899d78e3`; `blender.exe --version` and installed `license/license.md`. GPL-3.0-or-later and bundled dependency notices. Host Python workers use its `bpy` API for scene construction, render, preview and mesh finish. Clapperboard starts Blender as a process; local code run inside Blender is separately visible in the checkout. No Blender source changes observed. [Blender license](https://www.blender.org/about/license/) |
| three.js and Chrome | `runtime/three-0.180.0/SOURCE.json` identifies npm three.js 0.180.0 (MIT, three.js authors), archive SHA-256 `ad66d724565ee29a2467277fa84daa5ed0211d6b8d446e9ef29f6bae0cd14144`. Local full npm tree also has `examples/fonts/LICENSE` and `examples/fonts/droid/NOTICE`. Private Dimension Zero uses its WebGL library via `works/dimension_zero/browser_render.py` and `web/render.js`, selecting installed Chrome `158.0.8127.108` (Google Chrome terms, plus Chromium notices). Render-run directories can contain local copies. No library changes evidenced. [npm tarball](https://registry.npmjs.org/three/-/three-0.180.0.tgz) · [Google Chrome terms](https://www.google.com/chrome/terms/) |
| ComfyUI and Krea2 Edit | `runtime/comfyui-v0.45.0/comfyui_version.py` identifies release 0.45.0. GPL-3.0-or-later applies to upstream ComfyUI, with individual source notices and external Python packages. Clapperboard submits local/API workflows over HTTP and handles receipts. Local custom node `comfyui-krea2edit 2.0.0` identifies an Apache-2.0 source grant and lbouaraba upstream in `pyproject.toml`/LICENSE. The installed copy contains `__init__.py`, LICENSE and pyproject only. The ComfyUI local install has no verified exact source commit or change diff. The historical Krea2Edit validation pins the custom node to `13ef60f20828949becada815d3cbc371eb5ccaab` (module SHA-256 `20c89b7ac7a8c911c05a983b0c1b2b519b7feb7387d2f9d2cb6134ef1731bf77`). Its weights have separate terms. [ComfyUI upstream](https://github.com/Comfy-Org/ComfyUI) · [Custom node upstream](https://github.com/lbouaraba/comfyui-krea2edit) |
| Basalt and CUDA | `runtime/basalt-640211b/SOURCE.json` records MIT Basalt at `640211b1c008d2a745a0ba62aba7d2d900fcd646`, built locally and copied from LS5 to obtain the required KV-cache fix beyond v0.6.2. The local engine serves optional inference. No local source delta evidenced. Upstream bundled/adapted source notices cover Strata, Project Maya 1.1.17, ggml/llama.cpp (extracted at `3cf03257f219afbe7334045ff7c6a06ac68c627d`, tokenizer via `f5027fb21`), gguf-py, ExLlamaV3 `bd1f519172406a9560bd5c90e61000691bb69a07`, stb_image 2.30, Apache-2.0 Infernix/ninfer/ingine-batch/ERNIE/Qwen4 material, MIT DeepSeek chat encoding, and FFmpeg ABI declarations. Keep `THIRD_PARTY_LICENSES` with applicable copies. Separate copied CUDA 13.1.1 libraries are `cudart64_13.dll`, `cublas64_13.dll` and `cublasLt64_13.dll` and come under NVIDIA's CUDA toolkit terms. [Basalt upstream](https://github.com/jesdga95/basalt/tree/640211b1c008d2a745a0ba62aba7d2d900fcd646) · [NVIDIA CUDA EULA](https://docs.nvidia.com/cuda/eula/index.html) |
| TripoSR and TripoSG | Isolated source checkouts under `runs/ai3d-validation/upstream`: TripoSR `107cefdc244c39106fa830359024f6a2f1c78871` and TripoSG `fc5c40990181e2a756c4e0b1c2f4d6b5202faf8c`. Each root includes MIT text. TripoSG's `NOTICE` attributes BRIA RMBG under bria-rmbg-1.4, Diffusers under Apache-2.0 and HunyuanDiT and FlashVDM under Tencent community terms. Clapperboard's own subprocess worker imports the selected checkout path, uses its inference with foreground alpha and scikit-image marching cubes, bypasses BRIA inference and the optional restricted native extensions, and feeds GLB to Blender. Do not treat the complete upstream source tree as MIT-only solely from its root license. [TripoSR](https://github.com/VAST-AI-Research/TripoSR/tree/107cefdc244c39106fa830359024f6a2f1c78871) · [TripoSG notices](https://github.com/VAST-AI-Research/TripoSG/blob/fc5c40990181e2a756c4e0b1c2f4d6b5202faf8c/NOTICE) |
| Mosael | Proprietary local reference clone `.refs/Mosael`, tag v2.10.1, commit `81431d9feac2287854206c6f535aacacab289a27`. License permits evaluation, learning and personal non-commercial local use. Redistribution and commercial use require written permission. `knowledge/INDEX.md:67–85` and commit `ca7cdfe` document design research; the commit modifies only one Clapperboard Python file with four diff lines for the render ETA alongside documentation and ignore rules. The clone is ignored. No exact common Git object was found between 112 current Clapperboard source/text UI objects and 4559 reference objects in the selected Python/JS/TS/HTML/CSS/native/script extensions at 512 bytes or larger. This check does not establish provenance of modified snippets. [Recorded reference repository](https://github.com/Alndaly/Mosael/tree/81431d9feac2287854206c6f535aacacab289a27) |

Current CLI has no historical `production/failure_codes.py`, `production/assemble_comfy.py`, `integrations/StoryboardEditor/` or public release build scripts. Targeted `git grep` across tracked Python, JS and HTML for copyright/SPDX and explicit adaptation or vendoring found no code-lineage markers. This is an evidence scan for bundled and identifiable material. Source-level provenance for creative assets, model weights, and externally installed distributions is a separate question. The local H3 NCNN assessment explicitly records `NO_ADOPTION`, with source and license metadata reviewed and weights/binaries undownloaded. Evidence is `runs/native-ncnn-validation/assessment.json`. Historical LLM/cloud service interfaces are not software redistribution through these archives.

## Python distributions and license metadata

The tables below preserve installed `METADATA` declarations, preferring `License-Expression`, then `License`, then license classifiers. A generic family or unknown stays identified as such. The links derive from wheel metadata or the public mirror's historical dependency inventory. Optional runtime rows describe separate environments. A wheel may include native code under other terms, as the OpenCV and imageio examples show. To reproduce, enumerate the named `Lib/site-packages` using `importlib.metadata.distributions(path=[...])`, and inspect each `*.dist-info/licenses` and RECORD for fuller wheel contents.


Metadata credit records the listed author or maintainer label where available. Rights notices in the package carry the authoritative credit. An installed distribution is evidence of provisioned inventory. Specific imports or execution are reported above.

### Project venv, CPython 3.14.10

Evidence directory `.venv/Lib/site-packages` (4 distributions).

| Distribution | Version | Declared license | Source | Metadata credit |
|---|---|---|---|---|
| imageio-ffmpeg | 0.8.2 | BSD-2-Clause | [Upstream](https://github.com/imageio/imageio-ffmpeg) | imageio contributors |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | [Upstream](https://github.com/numpy/numpy) | Travis E. Oliphant et al. |
| opencv-python | 5.1.0.95 | Apache 2.0 | [Upstream](https://github.com/opencv/opencv-python) | OpenCV Team |
| pillow | 13.0.0 | MIT-CMU | [Upstream](https://github.com/python-pillow/Pillow) | Jeffrey 'Alex' Clark |

### Basalt helper environment, CPython 3.14.10

Evidence directory `runtime/basalt-640211b/.venv/Lib/site-packages` (10 distributions).

| Distribution | Version | Declared license | Source | Metadata credit |
|---|---|---|---|---|
| colorama | 0.4.6 | BSD License | [Upstream](https://github.com/tartley/colorama) | Jonathan Hartley |
| Jinja2 | 3.1.6 | BSD License | [Upstream](https://github.com/pallets/jinja/) | Unrecorded |
| MarkupSafe | 3.0.3 | BSD-3-Clause | [Upstream](https://github.com/pallets/markupsafe/) | Unrecorded |
| numpy | 2.5.3 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | [Upstream](https://github.com/numpy/numpy) | Travis E. Oliphant et al. |
| pillow | 12.3.0 | MIT-CMU | [Upstream](https://github.com/python-pillow/Pillow) | Jeffrey 'Alex' Clark |
| psutil | 7.2.2 | BSD-3-Clause | [Upstream](https://github.com/giampaolo/psutil) | Giampaolo Rodola |
| pypdf | 7.0.1 | BSD-3-Clause | [Upstream](https://github.com/py-pdf/pypdf) | Mathieu Fenniak |
| PyYAML | 6.0.3 | MIT | [Upstream](https://github.com/yaml/pyyaml) | Kirill Simonov |
| regex | 2026.9.10 | Apache-2.0 AND CNRI-Python | [Upstream](https://github.com/mrabarnett/mrab-regex) | Matthew Barnett |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | [Upstream](https://github.com/tqdm/tqdm) | Unrecorded |

### Isolated Tripo inference environment, CPython 3.11.18

Evidence directory `runs/ai3d-validation/env/Lib/site-packages` (50 distributions).

| Distribution | Version | Declared license | Source | Metadata credit |
|---|---|---|---|---|
| accelerate | 1.16.0 | Apache | [Upstream](https://github.com/huggingface/accelerate) | The Hugging Face team |
| anyio | 4.16.0 | MIT | [Upstream](https://github.com/agronholm/anyio) | Alex Grönholm |
| certifi | 2026.11.20 | MPL-2.0 | [Upstream](https://github.com/certifi/python-certifi) | Kenneth Reitz |
| charset-normalizer | 3.5.3 | MIT | [Upstream](https://github.com/jawah/charset_normalizer) | Ahmed R. TAHRI |
| click | 8.5.1 | BSD-3-Clause | [Upstream](https://github.com/pallets/click/) | Unrecorded |
| colorama | 0.4.6 | BSD License | [Upstream](https://github.com/tartley/colorama) | Jonathan Hartley |
| diffusers | 0.32.2 | Apache 2.0 License | [Upstream](https://github.com/huggingface/diffusers) | The Hugging Face team (past and future) with the help of all our contributors (https://github.com/huggingface/diffusers/graphs/contributors) |
| einops | 0.8.2 | MIT | [Upstream](https://github.com/arogozhnikov/einops) | Alex Rogozhnikov |
| filelock | 4.2.4 | MIT | [Upstream](https://github.com/tox-dev/py-filelock) | Unrecorded |
| fsspec | 2026.9.0 | BSD-3-Clause | [Upstream](https://github.com/fsspec/filesystem_spec) | Unrecorded |
| h11 | 0.16.0 | MIT | [Upstream](https://github.com/python-hyper/h11) | Nathaniel J. Smith |
| hf-xet | 1.8.0 | Apache-2.0 | [Upstream](https://github.com/huggingface/xet-core.git) | Unrecorded |
| httpcore2 | 2.18.0 | BSD-3-Clause | [Upstream](https://github.com/pydantic/httpx2/blob/main/src/httpcore2) | Tom Christie |
| httpx2 | 2.18.0 | BSD-3-Clause | [Upstream](https://github.com/pydantic/httpx2) | Tom Christie |
| huggingface_hub | 0.36.2 | Apache | [Upstream](https://github.com/huggingface/huggingface_hub) | Hugging Face, Inc. |
| idna | 3.21 | BSD-3-Clause | [Upstream](https://github.com/kjd/idna) | Kim Davies |
| ImageIO | 2.38.2 | BSD-2-Clause | [Upstream](https://github.com/imageio/imageio) | ImageIO contributors |
| importlib_metadata | 10.2.0 | Apache-2.0 | [Upstream](https://github.com/python/importlib_metadata) | Jason R. Coombs |
| jaxtyping | 0.3.11 | MIT (embedded text) | [Upstream](https://github.com/patrick-kidger/jaxtyping) | Patrick Kidger |
| Jinja2 | 3.1.6 | BSD License | [Upstream](https://github.com/pallets/jinja/) | Unrecorded |
| lazy-importer | 0.1.0 | Apache-2.0 | [Distribution metadata](https://pypi.org/project/lazy-importer/0.1.0/) | Unrecorded |
| lazy-loader | 0.6 | BSD-3-Clause | [Upstream](https://github.com/scientific-python/lazy-loader) | Scientific Python Developers |
| MarkupSafe | 3.0.3 | BSD-3-Clause | [Upstream](https://github.com/pallets/markupsafe/) | Unrecorded |
| mpmath | 1.3.0 | BSD | [Upstream](https://github.com/fredrik-johansson/mpmath) | Fredrik Johansson |
| networkx | 3.6.1 | BSD-3-Clause | [Upstream](https://github.com/networkx/networkx) | Aric Hagberg |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | [Upstream](https://github.com/numpy/numpy) | Travis E. Oliphant et al. |
| omegaconf | 2.4.0 | BSD License | [Upstream](https://github.com/hydra-ecosystem/omegaconf) | Omry Yadan |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | [Upstream](https://github.com/pypa/packaging) | Donald Stufft |
| pillow | 13.0.0 | MIT-CMU | [Upstream](https://github.com/python-pillow/Pillow) | Jeffrey 'Alex' Clark |
| psutil | 7.2.2 | BSD-3-Clause | [Upstream](https://github.com/giampaolo/psutil) | Giampaolo Rodola |
| PyYAML | 6.0.4 | MIT | [Upstream](https://github.com/yaml/pyyaml) | Kirill Simonov |
| regex | 2026.12.2 | Apache-2.0 AND CNRI-Python | [Upstream](https://github.com/mrabarnett/mrab-regex) | Matthew Barnett |
| requests | 2.34.2 | Apache-2.0 | [Upstream](https://github.com/psf/requests) | Kenneth Reitz |
| safetensors | 0.8.0 | Apache Software License | [Upstream](https://github.com/huggingface/safetensors) | Nicolas Patry, Luc Georges, Daniël De Kok |
| scikit-image | 0.26.0 | BSD-3-Clause (primary, additional notices in METADATA) | [Upstream](https://github.com/scikit-image/scikit-image) | Unrecorded |
| scipy | 1.17.1 | BSD-3-Clause (primary, additional bundled terms in metadata) | [Upstream](https://github.com/scipy/scipy) | Unrecorded |
| sympy | 1.14.0 | BSD | [Upstream](https://github.com/sympy/sympy) | SymPy development team |
| tifffile | 2026.3.3 | BSD-3-Clause | [Upstream](https://github.com/cgohlke/tifffile) | Christoph Gohlke |
| tokenizers | 0.20.3 | Apache Software License | [Upstream](https://github.com/huggingface/tokenizers) | Anthony MOI |
| torch | 2.8.0+cu128 | BSD-3-Clause | [Upstream](https://github.com/pytorch/pytorch) | PyTorch Team |
| torchvision | 0.23.0+cu128 | BSD | [Upstream](https://github.com/pytorch/vision) | PyTorch Core Team |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | [Upstream](https://github.com/tqdm/tqdm) | Unrecorded |
| transformers | 4.45.2 | Apache 2.0 License | [Upstream](https://github.com/huggingface/transformers) | The Hugging Face team (past and future) with the help of all our contributors (https://github.com/huggingface/transformers/graphs/contributors) |
| trimesh | 5.2.2 | MIT (embedded text) | [Upstream](https://github.com/mikedh/trimesh) | Michael Dawson-Haggerty |
| truststore | 0.10.5 | MIT | [Upstream](https://github.com/sethmlarson/truststore) | Seth Michael Larson, David Glick |
| typeguard | 4.6.1 | MIT | [Upstream](https://github.com/agronholm/typeguard) | Alex Grönholm |
| typing_extensions | 4.16.0 | PSF-2.0 | [Upstream](https://github.com/python/typing_extensions) | Guido van Rossum, Jukka Lehtosalo, Łukasz Langa, Michael Lee |
| urllib3 | 2.8.0 | MIT | [Upstream](https://github.com/urllib3/urllib3) | Andrey Petrov |
| wadler_lindig | 0.1.8 | Apache-2.0 (embedded text) | [Upstream](https://github.com/patrick-kidger/wadler_lindig) | Patrick Kidger |
| zipp | 4.1.2 | MIT | [Upstream](https://github.com/jaraco/zipp) | Jason R. Coombs |

The optional Foley graph uses phazei's ComfyUI-HunyuanVideo-Foley 1.2.6 at commit afd2960b8ad9036a9f55a15daf514112ff68e010. The GitHub source archive SHA-256 is 6101ee7aedc3ecd6f4a9366623db9efcc7b74850829d4093b6441fde2e06eab9. The custom node retains the Tencent Hunyuan Community License and the included upstream component notices. It runs in the existing optional ComfyUI runtime. The node, models and runtime packages are acquired separately from the Clapperboard distribution. [Pinned node](https://github.com/phazei/ComfyUI-HunyuanVideo-Foley/tree/afd2960b8ad9036a9f55a15daf514112ff68e010)

For the optional Foley node, verify the source archive hash and extract the archive contents into the existing ComfyUI runtime's custom_nodes/ComfyUI-HunyuanVideo-Foley directory. The tested ComfyUI environment adds diffusers 0.36.0, timm 1.0.24, accelerate 1.12.0, loguru 0.7.3, importlib-metadata 8.7.1, zipp 3.23.0 and win32-setctime 1.2.0 with uv pip install --no-deps. Keep the installed Torch, TorchVision and TorchAudio. The resolver command below acquires missing pinned weights after personal-use consent. Supply a work-relative MP4 cut to the exact frame count and FPS of a one- to ten-second cue.

~~~console
clapperboard dependencies resolve audio_foley --candidate hunyuanvideo-foley-xl --ensure --accept-license
clapperboard visual workflow native example audio_foley --run-id video-foley --video clip.mp4 --at-frame 0 --cue-frames 48 --prompt "A wooden block hits the floor" --accept-license
~~~

### Optional ComfyUI environment, CPython 3.11.18

Evidence directory `runtime/comfy-python/Lib/site-packages` (178 distributions).

| Distribution | Version | Declared license | Source | Metadata credit |
|---|---|---|---|---|
| addict | 2.4.0 | MIT License | [Upstream](https://github.com/mewwts/addict) | Mats Julian Olsen |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | [Upstream](https://github.com/aio-libs/aiohappyeyeballs) | J. Nick Koston |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | [Upstream](https://github.com/aio-libs/aiohttp) | Unrecorded |
| aiosignal | 1.4.0 | Apache 2.0 | [Upstream](https://github.com/aio-libs/aiosignal) | aiohttp team |
| alembic | 1.20.1 | MIT | [Upstream](https://github.com/sqlalchemy/alembic/) | Mike Bayer |
| aliyun-python-sdk-core | 2.16.1 | Apache License 2.0 | [Upstream](https://github.com/aliyun/aliyun-openapi-python-sdk) | Alibaba Cloud |
| aliyun-python-sdk-kms | 2.16.5 | Apache | [Upstream](http://develop.aliyun.com/sdk/python) | Aliyun |
| annotated-doc | 0.0.7 | MIT | [Upstream](https://github.com/fastapi/annotated-doc) | Sebastián Ramírez |
| annotated-types | 0.8.0 | MIT | [Upstream](https://github.com/annotated-types/annotated-types) | Adrian Garcia Badaracco, Samuel Colvin, Zac Hatfield-Dodds |
| antlr4-python3-runtime | 4.9.3 | BSD | [Upstream](http://www.antlr.org) | Eric Vergnaud, Terence Parr, Sam Harwell |
| anyascii | 0.3.3 | ISC License (ISCL) | [Upstream](https://github.com/anyascii/anyascii) | Hunter WB |
| anyio | 4.16.0 | MIT | [Upstream](https://github.com/agronholm/anyio) | Alex Grönholm |
| argbind | 0.3.9 | MIT License | [Upstream](https://github.com/pseeth/argbind/) | Prem Seetharaman |
| attrs | 26.1.0 | MIT | [Upstream](https://github.com/python-attrs/attrs) | Hynek Schlawack |
| audioread | 3.1.0 | MIT | [Upstream](https://github.com/beetbox/audioread) | Adrian Sampson |
| av | 18.1.1 | BSD-3-Clause | [Upstream](https://github.com/PyAV-Org/PyAV) | WyattBlue, Jeremy Lainé |
| blake3 | 1.0.11 | CC0-1.0 OR Apache-2.0 | [Upstream](https://github.com/oconnor663/blake3-py) | Jack O'Connor |
| brotli | 1.2.1 | MIT | [Upstream](https://github.com/google/brotli) | The Brotli Authors |
| certifi | 2026.11.20 | MPL-2.0 | [Upstream](https://github.com/certifi/python-certifi) | Kenneth Reitz |
| cffi | 2.1.1 | MIT-0 | [Upstream](https://github.com/python-cffi/cffi) | Armin Rigo, Maciej Fijalkowski |
| charset-normalizer | 3.5.3 | MIT | [Upstream](https://github.com/jawah/charset_normalizer) | Ahmed R. TAHRI |
| click | 8.5.1 | BSD-3-Clause | [Upstream](https://github.com/pallets/click/) | Unrecorded |
| cloudpickle | 3.1.3 | BSD-3-Clause | [Upstream](https://github.com/cloudpipe/cloudpickle) | The cloudpickle developer team |
| colorama | 0.4.6 | BSD License | [Upstream](https://github.com/tartley/colorama) | Jonathan Hartley |
| comfy-aimdo | 0.6.0 | GPL version 3 text in installed LICENSE, version qualifier unverified | [Upstream](https://github.com/Comfy-Org/comfy-aimdo) | rattus |
| comfy-kitchen | 0.2.41 | Apache-2.0 | [Upstream](https://github.com/Comfy-Org/comfy-kitchen) | Unrecorded |
| comfyui-embedded-docs | 0.5.17 | GPL-3.0 | [Upstream](https://github.com/Comfy-Org/embedded-docs) | Comfy-Org |
| comfyui_frontend_package | 1.59.1 | Unspecified/unknown | [Distribution metadata](https://pypi.org/project/comfyui-frontend-package/1.59.1/) | Unrecorded |
| comfyui_workflow_templates | 0.11.110 | MIT | [Distribution metadata](https://pypi.org/project/comfyui-workflow-templates/0.11.110/) | Comfy-Org |
| contourpy | 1.3.3 | License text in METADATA, SPDX unspecified | [Upstream](https://github.com/contourpy/contourpy) | Ian Thomas |
| contractions | 0.1.73 | MIT | [Upstream](https://github.com/kootenpv/contractions) | Pascal van Kooten |
| crcmod | 1.7 | MIT | [Upstream](http://crcmod.sourceforge.net/) | Ray Buvel |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | [Upstream](https://github.com/pyca/cryptography/) | The Python Cryptographic Authority and individual contributors |
| ctranslate2 | 4.9.0 | MIT | [Upstream](https://github.com/OpenNMT/CTranslate2) | OpenNMT |
| cycler | 0.12.1 | License text in METADATA, SPDX unspecified | [Upstream](https://github.com/matplotlib/cycler) | Thomas A Caswell |
| datasets | 3.6.0 | Apache 2.0 | [Upstream](https://github.com/huggingface/datasets) | HuggingFace Inc. |
| decorator | 5.3.2 | BSD-2-Clause | [Upstream](https://github.com/micheles/decorator) | Michele Simionato |
| dill | 0.3.8 | BSD-3-Clause | [Upstream](https://github.com/uqfoundation/dill) | Mike McKerns |
| docstring_parser | 0.18.0 | MIT | [Upstream](https://github.com/rr-/docstring_parser) | Marcin Kurczewski |
| einops | 0.8.2 | MIT | [Upstream](https://github.com/arogozhnikov/einops) | Alex Rogozhnikov |
| fastapi | 0.165.0 | MIT | [Upstream](https://github.com/fastapi/fastapi) | Sebastián Ramírez |
| faster-whisper | 1.2.1 | MIT | [Upstream](https://github.com/SYSTRAN/faster-whisper) | Guillaume Klein |
| filelock | 4.3.2 | MIT | [Upstream](https://github.com/tox-dev/filelock) | Unrecorded |
| flatbuffers | 25.12.19 | Apache 2.0 | [Upstream](https://github.com/google/flatbuffers) | Derek Bailey |
| fonttools | 4.68.0 | MIT | [Upstream](http://github.com/fonttools/fonttools) | Just van Rossum |
| frozenlist | 1.8.0 | Apache-2.0 | [Upstream](https://github.com/aio-libs/frozenlist) | aiohttp team |
| fsspec | 2026.9.0 | BSD-3-Clause | [Upstream](https://github.com/fsspec/filesystem_spec) | Unrecorded |
| funasr | 1.4.28 | The MIT License | [Upstream](https://github.com/modelscope/FunASR) | Speech Lab of Alibaba Group |
| gradio | 6.17.3 | Apache-2.0 | [Upstream](https://github.com/gradio-app/gradio) | Abubakar Abid, Ali Abid, Ali Abdalla, Dawood Khan, Ahsen Khaliq, Pete Allen, Ömer Faruk Özdemir, Freddy A Boulton, Hannah Blair |
| gradio_client | 2.5.0 | Apache-2.0 | [Upstream](https://github.com/gradio-app/gradio) | Abubakar Abid, Ali Abid, Ali Abdalla, Dawood Khan, Ahsen Khaliq, Pete Allen, Freddy Boulton |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | [Upstream](https://github.com/python-greenlet/greenlet) | Alexey Borzenkov |
| groovy | 0.1.2 | MIT License | [Upstream](https://github.com/gradio-app/groovy) | Abubakar Abid |
| h11 | 0.16.0 | MIT | [Upstream](https://github.com/python-hyper/h11) | Nathaniel J. Smith |
| hf-gradio | 0.4.1 | MIT | [Upstream](https://github.com/gradio-app/hf-gradio#) | Unrecorded |
| hf-xet | 1.8.0 | Apache-2.0 | [Upstream](https://github.com/huggingface/xet-core.git) | Unrecorded |
| httpcore | 1.0.9 | BSD-3-Clause | [Upstream](https://github.com/encode/httpcore) | Tom Christie |
| httpcore2 | 2.18.0 | BSD-3-Clause | [Upstream](https://github.com/pydantic/httpx2/blob/main/src/httpcore2) | Tom Christie |
| httpx | 0.28.1 | BSD-3-Clause | [Upstream](https://github.com/encode/httpx) | Tom Christie |
| httpx2 | 2.18.0 | BSD-3-Clause | [Upstream](https://github.com/pydantic/httpx2) | Tom Christie |
| huggingface_hub | 2.6.0 | Apache-2.0 | [Upstream](https://github.com/huggingface/huggingface_hub) | Hugging Face, Inc. |
| hydra-core | 1.3.8 | MIT | [Upstream](https://github.com/hydra-ecosystem/hydra) | Omry Yadan |
| idna | 3.21 | BSD-3-Clause | [Upstream](https://github.com/kjd/idna) | Kim Davies |
| inflect | 7.6.0 | MIT | [Upstream](https://github.com/jaraco/inflect) | Paul Dyson |
| jaconv | 0.5.0 | MIT License | [Upstream](https://github.com/ikegami-yukino/jaconv) | Yukino Ikegami |
| jamo | 0.4.1 | http://www.apache.org/licenses/LICENSE-2.0 | [Upstream](https://github.com/jdongian/python-jamo) | Joshua Dong |
| jaraco.functools | 4.6.0 | MIT | [Upstream](https://github.com/jaraco/jaraco.functools) | Jason R. Coombs |
| jieba | 0.42.1 | MIT | [Upstream](https://github.com/fxsjy/jieba) | Sun, Junyi |
| Jinja2 | 3.1.6 | BSD License | [Upstream](https://github.com/pallets/jinja/) | Unrecorded |
| jmespath | 1.1.0 | MIT | [Upstream](https://github.com/jmespath/jmespath.py) | James Saryerwinnie |
| joblib | 1.6.0 | BSD-3-Clause | [Upstream](https://github.com/joblib/joblib) | Gael Varoquaux |
| kaldifst | 1.9.2 | Apache-2.0 | [Upstream](https://github.com/k2-fsa/kaldifst) | Next-gen Kaldi development team |
| kaldiio | 2.18.1 | Unspecified/unknown | [Upstream](https://github.com/nttcslab-sp/kaldiio) | nttcslab-sp |
| kernels | 0.19.1 | Apache-2.0 | [Upstream](https://github.com/huggingface/kernels) | Daniel de Kok, David Holtz |
| kiwisolver | 1.5.1 | License text in METADATA, SPDX unspecified | [Upstream](https://github.com/nucleic/kiwi) | The Nucleic Development Team |
| kornia | 0.9.2 | Apache-2.0 | [Upstream](https://github.com/kornia/kornia) | Edgar Riba |
| kornia_rs | 0.2.0 | Apache Software License | [Upstream](https://github.com/kornia/kornia-rs) | Edgar Riba |
| lazy-loader | 0.6 | BSD-3-Clause | [Upstream](https://github.com/scientific-python/lazy-loader) | Scientific Python Developers |
| librosa | 0.11.0 | ISC | [Upstream](https://github.com/librosa/librosa) | Brian McFee, librosa development team |
| llvmlite | 0.50.0 | BSD-3-Clause (installed license text) | [Upstream](https://github.com/numba/llvmlite) | Unrecorded |
| Mako | 1.4.3 | MIT | [Upstream](https://www.makotemplates.org/) | Mike Bayer |
| markdown-it-py | 4.3.0 | MIT License | [Upstream](https://github.com/executablebooks/markdown-it-py) | Chris Sewell |
| MarkupSafe | 3.0.3 | BSD-3-Clause | [Upstream](https://github.com/pallets/markupsafe/) | Unrecorded |
| matplotlib | 3.11.2 | MIT (embedded text) | [Upstream](https://github.com/matplotlib/matplotlib) | John D. Hunter, Michael Droettboom |
| mdurl | 0.1.2 | MIT License | [Upstream](https://github.com/executablebooks/mdurl) | Taneli Hukkinen |
| modelscope | 1.40.3 | Apache-2.0 | [Upstream](https://github.com/modelscope/modelscope) | ModelScope team |
| modelscope-hub | 0.7.1 | Apache-2.0 | [Distribution metadata](https://pypi.org/project/modelscope-hub/0.7.1/) | ModelScope team |
| more-itertools | 11.2.1 | MIT | [Upstream](https://github.com/more-itertools/more-itertools) | Erik Rose |
| mpmath | 1.3.0 | BSD | [Upstream](https://github.com/fredrik-johansson/mpmath) | Fredrik Johansson |
| msgpack | 1.2.4 | Apache-2.0 | [Upstream](https://github.com/msgpack/msgpack-python/) | Inada Naoki |
| multidict | 7.2.1 | Apache-2.0 | [Upstream](https://github.com/aio-libs/multidict) | Andrew Svetlov |
| multiprocess | 0.70.16 | BSD-3-Clause | [Upstream](https://github.com/uqfoundation/multiprocess) | Mike McKerns |
| narwhals | 2.29.0 | MIT | [Upstream](https://github.com/narwhals-dev/narwhals) | Marco Gorelli |
| networkx | 3.6.1 | BSD-3-Clause | [Upstream](https://github.com/networkx/networkx) | Aric Hagberg |
| numba | 0.68.1 | BSD | [Upstream](https://numba.pydata.org) | Unrecorded |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | [Upstream](https://github.com/numpy/numpy) | Travis E. Oliphant et al. |
| omegaconf | 2.3.1 | BSD License | [Upstream](https://github.com/omry/omegaconf) | Omry Yadan |
| onnxruntime | 1.32.0 | MIT License | [Upstream](https://onnxruntime.ai) | Microsoft Corporation |
| opentelemetry-api | 1.45.2 | Apache-2.0 | [Upstream](https://github.com/open-telemetry/opentelemetry-python) | OpenTelemetry Authors |
| orjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | [Upstream](https://github.com/ijl/orjson) | Unrecorded |
| oss2 | 2.19.1 | MIT License | [Upstream](http://oss.aliyun.com) | Unrecorded |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | [Upstream](https://github.com/pypa/packaging) | Donald Stufft |
| pandas | 3.1.1 | BSD-3-Clause | [Upstream](https://github.com/pandas-dev/pandas) | The Pandas Development Team |
| pillow | 13.0.0 | MIT-CMU | [Upstream](https://github.com/python-pillow/Pillow) | Jeffrey 'Alex' Clark |
| platformdirs | 4.14.8 | MIT | [Upstream](https://github.com/tox-dev/platformdirs) | Unrecorded |
| pooch | 1.9.0 | BSD-3-Clause | [Upstream](https://github.com/fatiando/pooch) | The Pooch Developers |
| propcache | 0.5.4 | Apache-2.0 | [Upstream](https://github.com/aio-libs/propcache) | Andrew Svetlov |
| protobuf | 7.36.2 | 3-Clause BSD License | [Upstream](https://developers.google.com/protocol-buffers/) | Unrecorded |
| psutil | 7.2.2 | BSD-3-Clause | [Upstream](https://github.com/giampaolo/psutil) | Giampaolo Rodola |
| pyahocorasick | 2.3.1 | BSD-3-Clause and Public-Domain | [Upstream](http://github.com/WojciechMula/pyahocorasick) | Wojciech Muła |
| pyarrow | 26.0.1 | Apache-2.0 | [Upstream](https://github.com/apache/arrow) | Unrecorded |
| pycparser | 3.12 | BSD-3-Clause | [Upstream](https://github.com/eliben/pycparser) | Eli Bendersky |
| pycryptodome | 4.5.0 | BSD-2-Clause AND Unlicense AND MIT | [Upstream](https://github.com/Legrandin/pycryptodome/) | Helder Eijs |
| pydantic | 2.14.4 | MIT | [Upstream](https://github.com/pydantic/pydantic) | Samuel Colvin, Eric Jolibois, Hasan Ramezani, Adrian Garcia Badaracco, Terrence Dorsey, David Montague, Serge Matveenko, Marcelo Trylesinski, Sydney Runkle, David Hewitt, Alex Hall, Victorien Plot |
| pydantic-settings | 2.16.4 | MIT | [Upstream](https://github.com/pydantic/pydantic-settings) | Samuel Colvin, Eric Jolibois, Hasan Ramezani |
| pydantic_core | 2.50.5 | MIT | [Upstream](https://github.com/pydantic/pydantic/tree/main/pydantic-core) | Samuel Colvin, Adrian Garcia Badaracco, David Montague, David Hewitt, Sydney Runkle, Victorien Plot |
| pydub | 0.25.1 | MIT | [Upstream](http://pydub.com) | James Robert |
| Pygments | 2.21.0 | BSD-2-Clause | [Upstream](https://github.com/pygments/pygments) | Georg Brandl |
| pynndescent | 0.7.0 | BSD-2-Clause | [Upstream](http://github.com/lmcinnes/pynndescent) | Leland McInnes |
| PyOpenGL | 3.1.10 | BSD License | [Upstream](https://github.com/mcfletch/pyopengl) | Mike C. Fletcher |
| pyparsing | 3.3.3 | MIT | [Upstream](https://github.com/pyparsing/pyparsing.git) | Paul McGuire |
| python-dateutil | 4.0.0 | BSD-3-Clause | [Upstream](https://github.com/dateutil/dateutil) | Gustavo Niemeyer |
| python-dotenv | 1.2.4 | BSD-3-Clause | [Upstream](https://github.com/theskumar/python-dotenv) | Saurabh Kumar |
| python-multipart | 0.0.34 | Apache-2.0 | [Upstream](https://github.com/Kludex/python-multipart) | Andrew Dunham |
| pytz | 2026.6 | MIT | [Upstream](https://github.com/stub42/pytz.git) | Stuart Bishop |
| pywin32 | 312 | PSF | [Upstream](https://github.com/mhammond/pywin32) | Mark Hammond (et al) |
| PyYAML | 6.0.4 | MIT | [Upstream](https://github.com/yaml/pyyaml) | Kirill Simonov |
| RapidFuzz | 3.14.6 | MIT | [Upstream](https://github.com/rapidfuzz/RapidFuzz.git) | Max Bachmann |
| regex | 2026.12.2 | Apache-2.0 AND CNRI-Python | [Upstream](https://github.com/mrabarnett/mrab-regex) | Matthew Barnett |
| requests | 2.34.2 | Apache-2.0 | [Upstream](https://github.com/psf/requests) | Kenneth Reitz |
| rich | 15.0.0 | MIT | [Upstream](https://github.com/Textualize/rich) | Will McGugan |
| safehttpx | 0.1.7 | MIT License | [Upstream](https://github.com/gradio-app/safehttpx) | Abubakar Abid |
| safetensors | 0.8.0 | Apache Software License | [Upstream](https://github.com/huggingface/safetensors) | Nicolas Patry, Luc Georges, Daniël De Kok |
| scikit-learn | 1.9.1 | BSD-3-Clause | [Upstream](https://github.com/scikit-learn/scikit-learn) | Unrecorded |
| scipy | 1.17.1 | BSD-3-Clause (primary, additional bundled terms in metadata) | [Upstream](https://github.com/scipy/scipy) | Unrecorded |
| semantic-version | 2.10.0 | BSD | [Upstream](https://github.com/rbarrois/python-semanticversion) | Raphaël Barrois |
| sentencepiece | 0.2.3 | Apache-2.0 | [Upstream](https://github.com/google/sentencepiece) | Taku Kudo |
| setuptools | 78.1.0 | MIT License | [Upstream](https://github.com/pypa/setuptools) | Python Packaging Authority |
| shellingham | 1.5.4 | ISC License | [Upstream](https://github.com/sarugaku/shellingham) | Tzu-ping Chung |
| simpleeval | 1.0.8 | MIT | [Upstream](https://github.com/danthedeckie/simpleeval) | Daniel Fairhead |
| simplejson | 4.3.0 | MIT OR AFL-2.1 | [Upstream](https://github.com/simplejson/simplejson) | Bob Ippolito |
| six | 1.17.0 | MIT | [Upstream](https://github.com/benjaminp/six) | Benjamin Peterson |
| sortedcontainers | 2.4.0 | Apache 2.0 | [Upstream](http://www.grantjenks.com/docs/sortedcontainers/) | Grant Jenks |
| soundfile | 0.14.0 | BSD 3-Clause License | [Upstream](https://github.com/bastibe/python-soundfile) | Bastian Bechtold |
| soxr | 1.1.0 | LGPL-2.1-or-later | [Upstream](https://github.com/dofuuz/python-soxr) | KEUM Myungchul |
| spaces | 0.53.0 | Apache-2.0 | [Upstream](https://github.com/huggingface/huggingface_hub) | Charles Bensimon |
| spandrel | 0.4.2 | MIT | [Distribution metadata](https://pypi.org/project/spandrel/0.4.2/) | chaiNNer team |
| SQLAlchemy | 2.1.9 | MIT | [Upstream](https://github.com/sqlalchemy/sqlalchemy) | Mike Bayer |
| starlette | 1.10.0 | BSD-3-Clause | [Upstream](https://github.com/Kludex/starlette) | Tom Christie |
| sympy | 1.14.0 | BSD | [Upstream](https://github.com/sympy/sympy) | SymPy development team |
| tensorboardX | 2.6.5 | MIT | [Upstream](https://github.com/lanpa/tensorboardX.git) | Tzu-Wei Huang |
| textsearch | 0.0.24 | MIT | [Upstream](https://github.com/kootenpv/textsearch) | Pascal van Kooten |
| threadpoolctl | 3.8.0 | BSD-3-Clause | [Upstream](https://github.com/joblib/threadpoolctl) | Thomas Moreau |
| tiktoken | 0.14.0 | MIT (embedded text) | [Upstream](https://github.com/openai/tiktoken) | Shantanu Jain |
| tokenizers | 0.23.3 | Apache Software License | [Upstream](https://github.com/huggingface/tokenizers) | Nicolas Patry, Anthony Moi |
| tomlkit | 0.15.3 | MIT | [Upstream](https://github.com/python-poetry/tomlkit) | Sébastien Eustace |
| torch | 2.11.0+cu130 | BSD-3-Clause | [Upstream](https://github.com/pytorch/pytorch) | PyTorch Team |
| torch-complex | 0.4.4 | Apache Software License | [Upstream](https://github.com/kamo-naoyuki/torch_complex) | Naoyuki Kamo |
| torchaudio | 2.11.0+cu130 | BSD License | [Upstream](https://github.com/pytorch/audio) | Soumith Chintala, David Pollack, Sean Naren, Peter Goldsborough, Moto Hira, Caroline Chen, Jeff Hwang, Zhaoheng Ni, Xiaohui Zhang |
| torchcodec | 0.17.0+cu130 | BSD-3-Clause (installed license text) | [Upstream](https://github.com/pytorch/torchcodec) | PyTorch Team |
| torchsde | 0.2.6 | Apache Software License | [Upstream](https://github.com/google-research/torchsde) | Xuechen Li, Patrick Kidger |
| torchvision | 0.26.0+cu130 | BSD | [Upstream](https://github.com/pytorch/vision) | PyTorch Core Team |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | [Upstream](https://github.com/tqdm/tqdm) | Unrecorded |
| trampoline | 0.1.2 | MIT | [Upstream](https://gitlab.com/ferreum/trampoline) | UNKNOWN |
| transformers | 5.26.0 | Apache 2.0 License | [Upstream](https://github.com/huggingface/transformers) | The Hugging Face team (past and future) with the help of all our contributors (https://github.com/huggingface/transformers/graphs/contributors) |
| truststore | 0.10.5 | MIT | [Upstream](https://github.com/sethmlarson/truststore) | Seth Michael Larson, David Glick |
| typeguard | 4.6.1 | MIT | [Upstream](https://github.com/agronholm/typeguard) | Alex Grönholm |
| typer | 0.29.3 | MIT | [Upstream](https://github.com/fastapi/typer) | Sebastián Ramírez |
| typing-inspection | 0.4.5 | MIT | [Upstream](https://github.com/pydantic/typing-inspection) | Victorien Plot |
| typing_extensions | 4.16.0 | PSF-2.0 | [Upstream](https://github.com/python/typing_extensions) | Guido van Rossum, Jukka Lehtosalo, Łukasz Langa, Michael Lee |
| tzdata | 2026.6 | Apache-2.0 | [Upstream](https://github.com/python/tzdata) | Python Software Foundation |
| umap-learn | 0.6.0 | BSD | [Upstream](http://github.com/lmcinnes/umap) | Unrecorded |
| urllib3 | 2.8.0 | MIT | [Upstream](https://github.com/urllib3/urllib3) | Andrey Petrov |
| uvicorn | 0.54.0 | BSD-3-Clause | [Upstream](https://github.com/Kludex/uvicorn) | Tom Christie |
| voxcpm | 2.0.3 | Apache-2.0 | [Upstream](https://github.com/OpenBMB/VoxCPM.git) | OpenBMB |
| websockets | 17.4 | BSD-3-Clause | [Upstream](https://github.com/python-websockets/websockets) | Aymeric Augustin |
| wetext | 0.2.1 | Apache-2.0 | [Upstream](https://github.com/pengzhendong/wetext) | Zhendong Peng |
| xxhash | 4.1.0 | BSD-2-Clause | [Upstream](https://github.com/ifduyue/python-xxhash) | Yue Du |
| yarl | 1.25.1 | Apache-2.0 | [Upstream](https://github.com/aio-libs/yarl) | Andrew Svetlov |

### Historical app lock and bundled candidate

The two core ZIPs carry 40 identical pins. The local v2.1.0g candidate carries 31 unpacked distributions. A yes indicates metadata was read from that local candidate, with its version and package name matching the core lock. Other license and source entries come from historic mirror `THIRD_PARTY_LICENSES.json` and may be generic.

| Lock name | Version | Declared license | Local v2.1.0g candidate | Source |
|---|---|---|---|---|
| annotated-types | 0.8.0 | MIT | yes | [Upstream](https://github.com/annotated-types/annotated-types) |
| anyio | 4.16.0 | MIT | yes | [Upstream](https://github.com/agronholm/anyio) |
| attrs | 26.1.0 | MIT | yes | [Upstream](https://github.com/python-attrs/attrs) |
| cffi | 2.1.1 | MIT-0 | yes | [Upstream](https://github.com/python-cffi/cffi) |
| click | 8.5.1 | BSD-3-Clause | yes | [Upstream](https://github.com/pallets/click/) |
| colorama | 0.4.6 | BSD License | absent | [Upstream](https://github.com/tartley/colorama) |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | yes | [Upstream](https://github.com/pyca/cryptography/) |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | absent | [Upstream](https://greenlet.readthedocs.io) |
| h11 | 0.16.0 | MIT | yes | [Upstream](https://github.com/python-hyper/h11) |
| httpcore2 | 2.16.2 | BSD-3-Clause | yes | [Upstream](https://github.com/pydantic/httpx2/blob/main/src/httpcore2) |
| httpx2 | 2.16.2 | BSD-3-Clause | yes | [Upstream](https://github.com/pydantic/httpx2) |
| idna | 3.20 | BSD-3-Clause | yes | [Upstream](https://github.com/kjd/idna) |
| iniconfig | 2.3.1 | MIT | absent | [Upstream](https://github.com/pytest-dev/iniconfig) |
| jsonschema | 4.26.0 | MIT | yes | [Upstream](https://github.com/python-jsonschema/jsonschema) |
| jsonschema-specifications | 2025.9.1 | MIT | yes | [Upstream](https://github.com/python-jsonschema/jsonschema-specifications) |
| mcp | 2.3.0 | MIT | yes | [Upstream](https://github.com/modelcontextprotocol/python-sdk) |
| mcp-types | 2.3.0 | MIT | yes | [Upstream](https://github.com/modelcontextprotocol/python-sdk) |
| opentelemetry-api | 1.45.2 | Apache-2.0 | yes | [Upstream](https://github.com/open-telemetry/opentelemetry-python) |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | yes | [Upstream](https://github.com/pypa/packaging) |
| pillow | 13.0.0 | MIT-CMU | yes | [Upstream](https://github.com/python-pillow/Pillow) |
| playwright | 1.65.2 | Apache-2.0 | absent | [Upstream](https://github.com/Microsoft/playwright-python) |
| pluggy | 1.7.0 | MIT | absent | [Upstream](https://github.com/pytest-dev/pluggy) |
| pycparser | 3.12 | BSD-3-Clause | yes | [Upstream](https://github.com/eliben/pycparser) |
| pydantic | 2.14.3 | MIT | yes | [Upstream](https://github.com/pydantic/pydantic) |
| pydantic_core | 2.50.4 | MIT | yes | [Upstream](https://github.com/pydantic/pydantic/tree/main/pydantic-core) |
| Pygments | 2.21.0 | BSD-2-Clause | absent | [Upstream](https://pygments.org) |
| PyJWT | 2.15.1 | MIT | yes | [Upstream](https://github.com/jpadilla/pyjwt) |
| pytest | 9.2.0 | MIT | absent | [Upstream](https://docs.pytest.org/en/latest/) |
| python-multipart | 0.0.34 | Apache-2.0 | yes | [Upstream](https://github.com/Kludex/python-multipart) |
| pywin32 | 312 | PSF | yes | [Upstream](https://github.com/mhammond/pywin32) |
| PyYAML | 6.0.3 | MIT | absent | [Upstream](https://pyyaml.org/) |
| referencing | 0.37.0 | MIT | yes | [Upstream](https://github.com/python-jsonschema/referencing) |
| rpds-py | 2026.9.1 | MIT | yes | [Upstream](https://github.com/crate-py/rpds) |
| ruff | 0.17.5 | MIT | absent | [Upstream](https://docs.astral.sh/ruff) |
| sse-starlette | 3.7.0 | BSD-3-Clause | yes | [Upstream](https://github.com/sysid/sse-starlette) |
| starlette | 1.10.0 | BSD-3-Clause | yes | [Upstream](https://github.com/Kludex/starlette) |
| truststore | 0.10.5 | MIT | yes | [Upstream](https://github.com/sethmlarson/truststore) |
| typing-inspection | 0.4.5 | MIT | yes | [Upstream](https://github.com/pydantic/typing-inspection) |
| typing_extensions | 4.16.0 | PSF-2.0 | yes | [Upstream](https://github.com/python/typing_extensions) |
| uvicorn | 0.54.0 | BSD-3-Clause | yes | [Upstream](https://github.com/Kludex/uvicorn) |

## Optional external engines (3.1.0)

These engines run as external processes under the shared GPU lease and stay outside Clapperboard packages. The optional installers obtain the specified upstream releases with user consent.

| Engine | Upstream | License | Pinned release / SHA-256 | Notes |
|---|---|---|---|---|
| `engine.tela` | [sfumato-ai/tela](https://github.com/sfumato-ai/tela) | Sfumato Source-Available Community License 1.0 (not GPL-compatible; external interface only) | `v0.4.11`, windows zip `ee8327bd9f0ef267f01377f3daf216c4cc4a340d9f11370a5ebedd84958620fa`, w4a4 dll `89185f64d9551b9e45daa474f55fb4981e2d807f70c9c401d006da45aa51e4d0` | The free grant covers individuals for personal or non-commercial use, qualifying research institutions for non-commercial research or education, and entities with annual revenue and cumulative external funding each below USD 1M. The installer verifies both asset digests. Model terms apply independently. [Pinned Tela terms](https://github.com/sfumato-ai/tela/blob/v0.4.11/LICENSE) |
| ComfyUI one-click install | [Comfy-Org/ComfyUI](https://github.com/Comfy-Org/ComfyUI) | [GPL-3.0-or-later](https://github.com/Comfy-Org/ComfyUI/blob/v0.45.0/LICENSE) | tag `v0.45.0` | PyTorch wheel chosen from the driver's CUDA version; uv (Apache-2.0/MIT) downloads a managed Python 3.12. |

## H3 workflow references and optional nodes

| Reference | Revision | License | Use |
|---|---|---|---|
| [MiniMax H3 integrations](https://hailuoai.com/h3-open) | Official documentation | Reference only | H3 modes and input contracts. |
| [Comfy-Org workflow templates](https://github.com/Comfy-Org/workflow_templates/tree/be42bbea934d80421cbb5b3c3959850af54f46bd/templates) | `be42bbea934d80421cbb5b3c3959850af54f46bd` | [MIT](https://github.com/Comfy-Org/workflow_templates/blob/be42bbea934d80421cbb5b3c3959850af54f46bd/LICENSE) | Native ComfyUI H3 graph wiring reference. |
| [YixuAn H3 workflows](https://github.com/YixuAn-13/minimax-h3-comfyui-all-in-one/tree/28ae95f982c7eb9b2b3094c53dbfbdded823c561) | `28ae95f982c7eb9b2b3094c53dbfbdded823c561` | GPL-3.0-or-later for original code and graphs | Mode selection and video-only latent refinement reference. |
| [HuTX MiniMax H3 Studio](https://github.com/hu675522/HuTX-MiniMax-H3-Studio/tree/1641b7307a8942053a5856a17a1761178768b479) | `1641b7307a8942053a5856a17a1761178768b479` | GPL-3.0-or-later | Shared request reference. HuTX lists separate local speech and cloud dependencies. |
| [comfyui-AICG3D](https://github.com/JGRFW/comfyui-AICG3D/tree/60c2587e1fa46992d454d3b5b880f3ada09f654b) | `60c2587e1fa46992d454d3b5b880f3ada09f654b` | GPL-3.0 | Verified end-frame continuation reference. |
| [H3-Tiny FewStep](https://github.com/fuyi25/MiniMax-H3-Tiny/tree/408d92a0e86117400ad734514d603d96b286e1e6/comfyui) | `408d92a0e86117400ad734514d603d96b286e1e6` | [Apache-2.0](https://github.com/fuyi25/MiniMax-H3-Tiny/blob/408d92a0e86117400ad734514d603d96b286e1e6/LICENSE) | Optional ComfyUI loader and sigma schedule. The installer fetches two pinned files and verifies their SHA-256 values. Uses ComfyUI and its installed PyTorch. |
| [MiniMax H3 Block Cache (T8)](https://github.com/T8mars/comfyui-minimax-h3-blockcache-T8/tree/36336dcee1ecb49a5ee98426456aeb353c8535bd) | `36336dcee1ecb49a5ee98426456aeb353c8535bd` | [Apache-2.0](https://github.com/T8mars/comfyui-minimax-h3-blockcache-T8/blob/36336dcee1ecb49a5ee98426456aeb353c8535bd/LICENSE) | Optional ComfyUI FL2VA-family accelerator with CPU residual cache. The installer verifies the three source files and license. It reuses the installed H3 weights and adds no Python dependency. |
