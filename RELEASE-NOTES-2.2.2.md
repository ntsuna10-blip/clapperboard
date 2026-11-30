# Clapperboard 拍板 2.2.2 — Bonsai 27B Formal Local Production

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.2.2-release-20261201s.zip（114,452,681 bytes）
- SHA-256: 111635fdc84837b6911a7ecc004a36c2fbf8ecedcd39174431bc7c600a209fcd

## What changed

- Bonsai 2.5 27B PTQ1_0 MTP is now the formal primary local model.
- When GPU admission cannot satisfy Bonsai's 8500 MiB requirement, the provider runs the same verified Bonsai GGUF on CPU instead of switching models silently; Qwen3.5-4B remains the fallback if Bonsai cannot run at all.
- CPU profile uses the same model hash, runtime hash, security scan, loopback transport and on-demand unload. No weights or llama.cpp runtime are bundled.
- Voice-aware shot timing remains active.

## Formal scheduled receipt

- Entry: tools/scheduled_production.py --new-work-provider local-llama-cpp --shots 3.
- Operation: 6fe62f85-8273-46ff-9eed-2a05b1dac1f3.
- Model: bonsai-2.5-27b-ptq1_0-mtp-cpu (Bonsai 27B same weights; GPU admission skipped, CPU profile used).
- Usage: 441 input / 441 output tokens; response chatcmpl-8GPmL8MnpK4VmnzXzpGyQB7w44FhOSHq.
- Job nw-20261130-084439-6b02b3 COMPLETED; master b59c65cd6ce6d0c6c26d6cacc58340f5c5f33b0330eefba38c04f1c66723110f.
- 11.25s / 270 frames / 1080x1920 h264 bt709 / aac 48kHz mono; delivery verdict 9/9 PASS; voice_sanity pass.
- Timeline: planned 69/56/39 frames -> 90/90/90 frames (dialogue-window); no speed-up or truncation.

## Verification

- Build gates: extract/check/client/docs, placeholder parity, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy scan 0, MANIFEST/ZIP integrity — PASS.
- Bundled plugins: npr.illustration 1.2.0, blender.npr-scene 0.4.0, voice.voxcpm2 1.1.1 (source-only, external runtime/model).

## Preserved

- 2.2.0 and 2.2.1 releases remain published.
- 《深夜咖啡殘音》 master 9b64841a012fa821b9ec2b381adbc2b6447ac5551492e691d4da8e90e20a4d91 and 9/9 receipt remain valid; no re-acceptance.

## Known limitations

- Bonsai ran on CPU in this take because GPU free VRAM was below its 8500 MiB admission; this is recorded in the model alias and receipt.
- Voice TTS used the verified VoxCPM2 1.1.1 CPU path because GPU headroom was insufficient.
- Clean Windows install remains a non-blocking acceptance item.
- ComfyUI optional deployment is not bundled; Blender stays optional and user-supplied.
