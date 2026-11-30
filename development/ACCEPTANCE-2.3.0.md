# Acceptance Record — Clapperboard 2.3.0

Build: 2.3.0-release-20261201t
Source commit: 860cb21
ZIP SHA-256: 3bf68e2831233e7e1bc8ed85f0e485e6af38357ba45a70ac7c49b67e24952f25
ZIP size: 114,584,481 bytes

## Packaged formal chain

- Command: packaged app tools/Scheduled-Production.cmd --data-dir <isolated data> --new-work-provider local-llama-cpp --shots 3.
- Cmd used the bundled runtime and install-root data; scheduled_production resolved data/plugins; shot_assist local-llama-cpp route reached local_writing and llama.cpp.
- The package now contains Scheduled-Production.cmd, scheduled_production.py, daily_production.py, new_work_production.py, series_state.py and the director modules required by the chain.

## Formal scheduled production

- Operation 3d324080-fe17-41b6-9aec-adec24c3a993; model bonsai-2.5-27b-ptq1_0-mtp-cpu; usage 438/499; response chatcmpl-Iy5hW6ZIem3u4GdBrjazhD8inybjVXNM.
- Job nw-20261130-090228-7274c6 COMPLETED; master 9c899ebe7e8dd3ef05b630a107074263af9ae562c4478e2d0f589d4ad930a256.
- 11.25s/270f/1080x1920; verdict 9/9 PASS; voice_sanity pass; shot plan 56/56/56 -> 90/90/90 frames.

## Package gates

- extract/check/client/docs and placeholder parity: PASS.
- runtime imports, ffmpeg/ffprobe: PASS.
- bundled plugin install: npr.illustration 1.2.0, blender.npr-scene 0.4.0, voice.voxcpm2 1.1.1: PASS.
- capability catalog 52/8/12: PASS; privacy marker scan 0; MANIFEST/ZIP integrity: PASS.

## Preserved

- Previous releases and tags remain; 《深夜咖啡殘音》 9b64841a... and 9/9 receipt preserved.
