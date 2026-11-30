# Clapperboard 拍板 2.3.0 — Packaged Formal Local Entry

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.3.0-release-20261201t.zip（114,584,481 bytes）
- SHA-256: 3bf68e2831233e7e1bc8ed85f0e485e6af38357ba45a70ac7c49b67e24952f25

## What changed

- The packaged formal scheduled entry now works from the installed tree: tools/Scheduled-Production.cmd resolves the bundled runtime and install-root data.
- scheduled_production resolves data/plugins for local-llama-cpp, and the package now includes scheduled/daily/new-work/series_state plus the director-bridge dependencies.
- The local provider chain is: formal scheduled cmd -> scheduled_production -> daily/new-work -> shot_assist local provider -> local_writing -> llama.cpp.
- Bonsai 2.5 27B PTQ1_0 MTP is the primary local model; same-model CPU inference is used when GPU admission cannot satisfy its 8500 MiB requirement. Qwen3.5-4B remains fallback.

## Formal scheduled receipt

- Entry: packaged tools/Scheduled-Production.cmd --new-work-provider local-llama-cpp --shots 3.
- Operation: 3d324080-fe17-41b6-9aec-adec24c3a993.
- Model: bonsai-2.5-27b-ptq1_0-mtp-cpu; usage 438 input / 499 output; response chatcmpl-Iy5hW6ZIem3u4GdBrjazhD8inybjVXNM.
- Job nw-20261130-090228-7274c6 COMPLETED; master 9c899ebe7e8dd3ef05b630a107074263af9ae562c4478e2d0f589d4ad930a256.
- 11.25s / 270 frames / 1080x1920 h264 bt709 / aac 48kHz mono; delivery verdict 9/9 PASS; voice_sanity pass.
- Timeline: planned 56/56/56 frames -> 90/90/90 frames (dialogue-window); no speed-up or truncation.

## Verification

- Build gates passed: extract/check/client/docs, placeholder parity, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy scan 0, MANIFEST/ZIP integrity.
- Bundled plugins: npr.illustration 1.2.0, blender.npr-scene 0.4.0, voice.voxcpm2 1.1.1 (source-only, external runtime/model).

## Preserved

- 2.2.0, 2.2.1 and 2.2.2 releases remain published; tags/packages are not overwritten.
- 《深夜咖啡殘音》 master 9b64841a012fa821b9ec2b381adbc2b6447ac5551492e691d4da8e90e20a4d91 and its 9/9 receipt remain valid; no re-acceptance.

## Known limitations

- Bonsai ran on CPU in this verification because free GPU VRAM was below its 8500 MiB admission; the model alias and receipt record this. Qwen fallback remains available.
- Clean Windows install remains a non-blocking acceptance item.
- ComfyUI optional deployment is not bundled; Blender remains optional and user-supplied.
