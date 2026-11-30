# Acceptance Record — Clapperboard 2.2.1

Build: 2.2.1-release-20261201r
Source commit: 860cb21
ZIP SHA-256: ddd0587248a3df6b05b392ffd4c69a21833c2b10ae7210f4a8ba2a4de7f39f81

## Package gates

- extract/check/client/docs and placeholder parity: PASS.
- runtime imports, ffmpeg/ffprobe: PASS.
- bundled plugin install: npr.illustration 1.2.0, blender.npr-scene 0.4.0, voice.voxcpm2 1.1.1 (GPL-3.0-only): PASS.
- capability catalog 52 entries / 8 retired / 12 formal: PASS.
- privacy marker scan: 0 hits; MANIFEST and ZIP integrity: PASS.

## Formal scheduled local production

- Entry: tools/scheduled_production.py --new-work-provider local-llama-cpp --shots 3.
- Primary model configuration: Bonsai 2.5 27B PTQ1_0 MTP; fallback Qwen3.5-4B.
- Bonsai attempt rejected by host admission (free VRAM below the 8500 MiB requirement); Qwen fallback selected automatically and recorded in the receipt.
- Operation 95df62c0-1381-4c23-a50d-61ecaee99531; model qwen3.5-4b-q4-k-m; usage 441/445.
- Job nw-20261130-083613-f0989e COMPLETED; master f097bfec64db0c748c8c32a929faa53679e50761e6992f779439c0503347c077.
- 11.25s/270f/1080x1920; verdict 9/9 PASS; voice_sanity pass.
- Shot plan 39/43/39 -> 90/90/90 frames from measured dialogue window.

## Preserved evidence

- 2.2.0 release and receipts remain; no existing tag or package was overwritten.
- 《深夜咖啡殘音》 master 9b64841a... and 9/9 receipt preserved; no repeated acceptance.
