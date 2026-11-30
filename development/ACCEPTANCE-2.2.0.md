# Acceptance Record — Clapperboard 2.2.0

Build: 2.2.0-release-20261201q
Source commit: 860cb21
ZIP SHA-256: 4949cf52e89d2401095515ef371df59ae0aa90b399f7955971705a13d3094809

## Build/package gates

- app extract.py --check: 1503 keys, source catalog matches.
- i18n check: all ten catalogs complete, placeholder parity, no script leaks.
- docs check: 503 checks passed; client check: 1499 translation pairs.
- bundled plugin install gate: npr.illustration 1.2.0, blender.npr-scene 0.4.0, voice.voxcpm2 1.1.1 GPL-3.0-only.
- capability catalog: 52 entries, 8 retired identities, 12 formal; web/capabilities.json matches.
- runtime imports, ffmpeg/ffprobe smoke: PASS.
- privacy marker scan: 0 hits; ZIP MANIFEST/version integrity: PASS.
- Build gates summary in BUILD.json; scan report verdict passed.

## Local creation acceptance

- Formal scheduled entry: tools/scheduled_production.py --new-work-provider local-llama-cpp.
- Model call operation: db5882e2-0316-4ad4-810e-71def153db20 (qwen3.5-4b-q4-k-m, 389 input / 248 output tokens, response chatcmpl-xi7dxrI9r7acdHcx8YvHsBZjxrLBWOf4).
- Job nw-20261130-081123-8dd327 COMPLETED; master 81fbdd9058d3f78841479f48c413f29b1fe1fb06284f4736217e2d9137a23d67; 7.5s/180f/1080x1920 h264 bt709 aac48k mono.
- Delivery verdict 9/9 PASS, voice_sanity pass, ASR recognition mean 0.863.
- GPU host admission enforced; local model loaded on demand and stopped after generation.

## Voice/timeline fix

- Core compute_retimed_shot_frames expands each shot to the measured dialogue window; the verified run planned 48/43 frames and produced 90/90 frames.
- No voice speed-up or truncation; 16 kHz mislabel and 3x-slow cases remain fail-closed.
- Because the host had less than the declared 8 GiB + 1 GiB reserve free for GPU TTS, the verified take used the same voice.voxcpm2 1.1.1 model on CPU; no unverified voice model was substituted.

## Not in this release

- Clean Windows install acceptance (separate, non-blocking).
- ComfyUI optional deployment payload; Blender remains optional and user-supplied.
