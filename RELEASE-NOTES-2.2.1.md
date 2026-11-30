# Clapperboard 拍板 2.2.1 — Bonsai Primary, Qwen Fallback

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.2.1-release-20261201r.zip（114,448,223 bytes）
- SHA-256: ddd0587248a3df6b05b392ffd4c69a21833c2b10ae7210f4a8ba2a4de7f39f81

## What changed

- Local creative provider: Ternary Bonsai 2.5 27B PTQ1_0 MTP is the primary local model; Qwen3.5-4B remains the compatible fallback.
- Both profiles still go through host admission, loopback-only inference and on-demand load/unload. Model weights and llama.cpp runtime are user-supplied and never bundled.
- Qwen fallback admission is calibrated to its measured VRAM footprint; Bonsai stays at 8500 MiB and is skipped when free VRAM is insufficient.

## Verification

- Formal scheduled entry: tools/scheduled_production.py --new-work-provider local-llama-cpp --shots 3.
- Model call operation: 95df62c0-1381-4c23-a50d-61ecaee99531.
- Model: qwen3.5-4b-q4-k-m (Bonsai primary attempt was rejected by GPU admission because free VRAM was below the Bonsai requirement; the configured fallback was used).
- Usage: 441 input / 445 output tokens; response chatcmpl-M17et3Y9pX77M52KhJXR8pDyeqrZaNZQ.
- Job nw-20261130-083613-f0989e COMPLETED; master f097bfec64db0c748c8c32a929faa53679e50761e6992f779439c0503347c077.
- 11.25s / 270 frames / 1080x1920 h264 bt709 / aac 48kHz mono; delivery verdict 9/9 PASS; voice_sanity pass.
- Timeline: planned 39/43/39 frames -> 90/90/90 frames (dialogue-window); no speed-up or truncation.
- Build gates passed: i18n/docs/client/extract/placeholder, runtime imports, ffmpeg/ffprobe, bundled plugin install, capability catalog, privacy scan 0, ZIP integrity.

## Preserved

- Clapperboard 2.2.0 release remains published.
- 《深夜咖啡殘音》 accepted master 9b64841a012fa821b9ec2b381adbc2b6447ac5551492e691d4da8e90e20a4d91 and its 9/9 receipt remain valid; no re-acceptance was run.

## Known limitations

- Bonsai primary could not run on this host in this take because free VRAM was below its 8500 MiB admission; Qwen fallback was used and is recorded, not hidden.
- Voice TTS used the verified VoxCPM2 1.1.1 CPU path because GPU headroom was reserved for the local model/pipeline; same model and voice contract.
- Clean Windows install remains a separate non-blocking acceptance item.
