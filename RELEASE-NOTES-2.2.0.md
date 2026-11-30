# Clapperboard 拍板 2.2.0 — Local Creation & Voice Timeline

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.2.0-release-20261201q.zip（114,448,223 bytes）
- SHA-256: 4949cf52e89d2401095515ef371df59ae0aa90b399f7955971705a13d3094809

## What is new

- Optional local creation engine: llama.cpp local inference for Studio writing assistance and scheduled new-work.
- Model profiles for Qwen3.5-4B-Q4_K_M and Ternary Bonsai 2.5 27B PTQ1_0 MTP; weights/runtime are separate downloads and never bundled.
- Voice-aware shot timing: shot length follows the measured dialogue window; voice is not sped up or truncated.
- Optional voice.voxcpm2 1.1.1 source-only plugin bundled; VoxCPM2 model/runtime remain external.
- Capability catalog restored for optional llama.cpp local models/assistant; ComfyUI/voai remain retired.
- Ten-language catalog fixes for the new assist-provider UI.

## Requirements / model setup

- The app itself is self-contained; local creation needs a compatible llama.cpp runtime and GGUF model supplied by the user.
- VoxCPM2 TTS needs the VoxCPM2 model and a Python environment with the voxcpm package; set LS5_VOX_PYTHON and LS5_VOX_MODEL.
- Blender remains optional; the bundled blender.npr-scene adapter fails closed without Blender.

## Verification

- Build gates passed: extract/check/client/docs, placeholder parity, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy scan 0 hits, ZIP integrity.
- Formal scheduled local master: job nw-20261130-081123-8dd327, master 81fbdd9058d3f78841479f48c413f29b1fe1fb06284f4736217e2d9137a23d67, 7.5s / 180 frames / 1080x1920, delivery verdict 9/9 PASS, voice sanity pass.
- Shot plan was extended from 48/43 to 90/90 frames from the measured dialogue window.
- Clean Windows install remains a separate non-blocking acceptance item for this release.

## Known limitations

- No model weights, LoRA, voice assets, private characters, channel data or API keys are included.
- ComfyUI optional deployment is not bundled in this release; Blender is optional and user-supplied.
- The installed package does not include the development-only new_work CLI; Studio writing assistance and scheduled production are the shipped entry points.
