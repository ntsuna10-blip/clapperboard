# Acceptance Record — Clapperboard 2.2.2

Build: 2.2.2-release-20261201s
Source commit: 860cb21
ZIP SHA-256: 111635fdc84837b6911a7ecc004a36c2fbf8ecedcd39174431bc7c600a209fcd
ZIP size: 114,452,681 bytes

## Package gates

- extract/check/client/docs and placeholder parity: PASS.
- runtime imports, ffmpeg/ffprobe: PASS.
- bundled plugin install: npr.illustration 1.2.0, blender.npr-scene 0.4.0, voice.voxcpm2 1.1.1 (GPL-3.0-only): PASS.
- capability catalog 52 / 8 retired / 12 formal: PASS.
- privacy marker scan 0; MANIFEST/ZIP integrity: PASS.

## Formal scheduled production

- Entry: tools/scheduled_production.py --new-work-provider local-llama-cpp --shots 3.
- Primary model Bonsai 2.5 27B PTQ1_0 MTP; GPU admission skipped because free VRAM was below 8500 MiB; same-model CPU profile selected.
- Operation 6fe62f85-8273-46ff-9eed-2a05b1dac1f3; model alias bonsai-2.5-27b-ptq1_0-mtp-cpu; usage 441/441; response chatcmpl-8GPmL8MnpK4VmnzXzpGyQB7w44FhOSHq.
- Job nw-20261130-084439-6b02b3 COMPLETED; master b59c65cd6ce6d0c6c26d6cacc58340f5c5f33b0330eefba38c04f1c66723110f.
- 11.25s/270f/1080x1920; delivery verdict 9/9 PASS; voice_sanity pass.
- Shot plan 69/56/39 -> 90/90/90 frames from measured dialogue window.

## Preserved

- 2.2.0/2.2.1 releases, tags and assets remain.
- 《深夜咖啡殘音》 master 9b64841a... and 9/9 receipt remain; no repeated acceptance.
