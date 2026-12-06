# Third-party licenses and provenance

The original Clapperboard software is GPL-3.0-only, Copyright © 2026 林宏達. The detailed inventory records the audit baseline and its evidence. “External” means the
user obtains the software, weights or service separately. “Historical”
describes the archived 2.x release line. A local installation or use receipt
shows execution or provenance within its recorded scope.

- [Code, runtimes and installed dependencies](code.md)
- [Model weights and production assets](models.md)
- [Research, prompts and design references](research.md)
- [Archived public license](historical/LICENSE) · [Archived third-party notices](historical/THIRD_PARTY_NOTICES.md) · [Archived FFmpeg source offer](historical/SOURCE-OFFER.md)

`LicenseRef-…` identifies custom terms, which must be read at their source.
An unresolved license, pin or attribution is recorded as such. Retain
upstream rights notices and applicable terms if incorporating or conveying
copies. In particular, check model rules for noncommercial use, revenue
thresholds, geographic limits, and any output or derivative conditions.

## Distribution classification

**Bundled** means that the reviewed wheel or source distribution conveys a
copy. **External** means that users separately obtain the item and may
connect it through the existing interface where its terms allow that use.
A separate process or API describes the integration boundary. Each external
use still requires its own authorization and terms. **Inspiration** means
a reference for independently implemented design or engineering concepts.
Historical circulation is recorded separately from the current package.

Permissive code under MIT, BSD-2-Clause, BSD-3-Clause or Apache-2.0 can
generally be combined with GPLv3 code with its applicable notices and,
for Apache-2.0 material, applicable NOTICE and change markings. The
concrete files, copyright statements, modifications and license versions
still matter. Software grants do not automatically cover weights, outputs
or bundled media. Custom terms with extra restrictions and unclear grants
are outside the reviewed package. [GNU licensing FAQ](https://www.gnu.org/licenses/gpl-faq.html) · [Apache Software Foundation compatibility statement](https://www.apache.org/licenses/GPL-compatibility.html)

| Item | Current classification | Release boundary and evidence |
| --- | --- | --- |
| Original Clapperboard code, recipe/config metadata shipped by the package, tests in sdist | bundled | GPL-3.0-only for original software. Author and maintainer 林宏達. LICENSE, COPYRIGHT and package metadata. |
| Copyright, attribution, citation, upstream license texts and historical offer records | bundled | Recorded rights and notices remain attached to their respective material. Historical records provide evidence for older releases. |
| comfyui-auto-drama failure taxonomy and assembly lineage | historical bundled | MIT notice preserved. Both v2.4.x core ZIPs carried the lineage. Current package does not carry those historical modules. |
| ComfyUI-StoryboardEditor integration | historical bundled | MIT adaptation in public source mirror. Both inspected v2.4.x core ZIPs omitted the integration. Current package carries its archived license text. |
| CPython, setuptools and installed Python distributions | external | User-provisioned Python and build environment. Versions/licenses for each recorded distribution in [code audit](code.md). Older 2.1.x archives have separate obligations. |
| Blender | external | GPL-3.0-or-later, user-installed process. Local bpy worker code ships with Clapperboard. |
| FFmpeg/ffprobe, imageio-ffmpeg's executable and OpenCV's media library | external | External process/wrappers. Individual builds, shared-library terms and historic FFmpeg source offer are documented in [code audit](code.md). |
| ComfyUI v0.45.0 | external | GPL-3.0-or-later process/API. The optional one-click installer reuses a local installation or creates a managed Python environment. Custom nodes and workflow weights have independent terms. |
| Tela v0.4.11 | external | Sfumato Source-Available Community License 1.0. Available through an optional consent-based installer with pinned downloads. MiniMax-H3 weights follow separate terms. See [code audit](code.md). |
| Krea2Edit custom node | external | Apache-2.0 source grant for the node. The Identity Edit V2 weights and outputs follow separate conditions. |
| Basalt and CUDA | external | MIT engine with its upstream notices and separate NVIDIA runtime terms. |
| three.js and Chrome | external | MIT library and browser's own terms. Private Dimension Zero path. |
| TripoSR/TripoSG source runtimes | external | MIT code with separate embedded or optional component notices. BRIA RMBG-1.4 inference was bypassed. |
| Codex, Claude, Antigravity, DeepSeek, Comfy Cloud and other service adapters | external | User-provisioned service or CLI, use governed by provider terms and user authorization. Clapperboard's own adapter code ships with the core. |
| Qwen4 NVFP4, Qwen encoders, UMT5-XXL and model VAEs | external | Each artifact has its own publisher, pin and grant. See [model inventory](models.md). |
| Krea 2 Turbo | external | Krea Community terms. Revenue, notices and commercial/output conditions apply. |
| Krea 2 Identity Edit V2 | external | Noncommercial evaluation under the recorded permissions. Commercial use requires separate authorization. |
| FLUX.2 Klein and actual FLUX.2 VAE | external | Exact Klein UNet/encoder are Apache-2.0. The observed VAE's file-specific grant remains unresolved. Hold redistribution of that VAE. |
| SeedVR2 3B and RelayVSR 2× | external | Apache-2.0 for the reviewed weights. [Pinned model sources](models.md#optional-resolver-weights-in-320). |
| FLUX 3 Image Klein and LTX-2.5 | external | Gated community terms with distinct commercial conditions and component grants. [Pinned model sources](models.md#optional-resolver-weights-in-320). |
| Qwen-Image-2.1 Turbo | external | Qwen Research terms apply to the generator and VAE. Explicit noncommercial use in Clapperboard. Separate Qwen permission for commercial use. [Pinned model sources](models.md#optional-resolver-weights-in-320). |
| Wan2.2 I2V/TI2V, Wan 2.1/2.2 VAE, VACE 1.3B, Depth Anything 3 | external | Apache-2.0 evidence for reviewed artifacts. |
| ACE-Step 1.5 Turbo, Stable Audio 3 Small SFX, T5Gemma | external | Component-specific MIT or custom conditions in [model inventory](models.md). Stable Audio entry records historical validation. |
| TripoSR, TripoSG, BiRefNet, Real-ESRGAN weights | external | Exact artifact licenses and test scope in [model inventory](models.md). |
| HunyuanVideo-Foley XL | external | Custom territorial terms. The resolver uses the pinned official weights and requires consent for personal-use evaluation. |
| MiniMax-H3 | external | Tela uses separately provisioned weights under the applicable model terms. See [model inventory](models.md). The evaluated NCNN route remains historical. |
| Four Krea Turbo Studio images | external | Local copies with TEST_ONLY/PENDING receipts. Studio defaults to core CSS and optionally reads separately supplied hash-matching files. No package copies. |
| Private Dimension Zero source/film, Poly Haven HDRI, terrain tiles and fonts | external | Private work materials remain outside package artifacts. For reusable inputs credit sources and verify individual grants. |
| PicoTrex and ZeroLu prompt caches | external | Local caches only. Their code/text notices are documented; separately authored examples and imagery need individual review. |
| 16 convergence references, Mosael and LS5 rules | inspiration | Source-specific credit in [research audit](research.md). Scope is design and rules, with historic executable provenance tracked in [code audit](code.md). |
| R01–R60, style research and local art lessons | inspiration | Reference by source ID and credit. Full research and private reference material stay outside the package artifacts. |

## Restricted or unresolved rights

| Artifact or source | Scope |
| --- | --- |
| Krea 2 Identity Edit V2 | **Noncommercial evaluation only** under the existing permissions. A separate written commercial license from the adapter author is required for commercial use, alongside applicable Krea terms. |
| Krea 2 Turbo | Community terms apply to the model, derivatives and outputs. Commercial use under that grant requires revenue below US$1 million under the agreement's calculation, or the applicable enterprise license. The four optional local Studio PNGs have `TEST_ONLY` / `PENDING` receipts. Their release status remains open. |
| Actual Klein-path FLUX.2 VAE | The receipt's exact VAE matches bytes in a noncommercial-tagged FLUX.2 [dev] repack. It differs from the same-name VAE in the Apache Klein repack. Applicable file-specific grant unresolved. |
| HunyuanVideo-Foley XL | **Territorial restriction:** the recorded license excludes the EU, UK and South Korea. Video-conditioned Foley is a local, opt-in evaluation route. |
| MiniMax H3 | **Territorial restriction:** the examined license excludes the EU, UK, South Korea and US. The evaluated H3 NCNN route was not adopted. |
| Mosael; third-party research, prompts and media | Mosael's examined proprietary terms authorize evaluation, learning and personal noncommercial use. Image, prompt and research rights are separate from repository source licenses. See the provenance register for unresolved items. |

## Historical release evidence

- The local mirror at `runs/public-withdrawal/repo-mirror.git` preserves the
  withdrawn public `main` at `8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`.
  Its original authorization documents are preserved byte for byte under
  `historical/`, including GPL-3.0-only for the withdrawn release and the
  earlier MIT notice through v2.0.2. Their scope is the historic release.
- Local ZIPs for v2.4.3 and v2.4.4 match their archived release metadata
  SHA-256s. Each has 236 entries. No .exe, .dll, .whl, model/weight or
  media payloads were identified in these two ZIPs. Both contained adapted
  MIT comfyui-auto-drama lineage with no accompanying LICENSE, LICENSES/,
  NOTICE or source-offer entry found. Neither ZIP contains GPL license text. Preserve the GPL and the original MIT notice with
  the affected historical source and make the missing notices available to
  prior recipients when addressing that gap. The archived ZIPs remain
  evidence of what was conveyed.
- The maintainer and the withdrawal receipt confirm that 2.1.x packages
  conveyed FFmpeg executables. The written offer stays in force until at
  least November 2029. Two separately located candidate bundles, v2.1.0g
  and v2.1.9p, match their recorded digests. Those checks establish the
  contents of the candidate files. Match individual source requests to the
  package build and retain the applicable CPython and wheel notices.
- `runs/public-withdrawal/source-offer/` has a local FFmpeg source archive
  for `c179411bbb2864cc71323d3055acda25d5c2aace`. Reconstruct the exact
  build/packaging inputs and verify scope against each distributed build
  before considering the historical offer fulfilled. The local archive matched
  its recorded SHA-256 `4270bde68c027b376899f26f7973e213aeaa5ddb6fef8a352e0d6ee457766c67`. The copied
  [source offer](historical/SOURCE-OFFER.md) is an archival record.
- `runs/public-withdrawal/receipt.json` records six release-asset downloads.
  Earlier recipients and external copies may exist. Local checks did not
  establish recipient identities or complete the historical remediation.
