# Clapperboard 拍板 2.4.1 — Director-Locked Timeline

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.4.1-release-20261201v.zip（114,586,312 bytes）
- SHA-256: f5d1b31b685c42031903d8937d1a820a43a6a240d212c7497496e0f5d054937f

## Fixed

- Removed the previous max(plan, dialogue-window) behavior. The director plan is now the hard timeline.
- Voice that exceeds the locked shot window fails closed with AUDIO_WINDOW_OVER_PLAN; the core never extends a shot to match the WAV.
- Director planning estimate is decoupled from the calibrated voice sanity rate.
- Formal deepseek-flash take: director-locked 109/95/102 frames, dialogue 90/90/90; no extension.
- Master 4420ed1425fe28f271c7765fc974081624c7b8ff3f4d81c1fd5d0302f108ed4c; delivery verdict 9/9 PASS; voice pass.
- Job nw-20261130-110324-38a421; operation bd2d6357-abfe-47a7-aa38-ab1c48e9fb50; usage 411/352.

## Still open

- Studio services UI still lacks a DeepSeek row/assist option; provider/CLI/scheduled path works.
- VoxCPM2 mainline llama.cpp native TTS has not passed a real dubbing acceptance.
- Plugin migration audit is not complete; this release does not claim a new plugin architecture.

## Preserved

- v2.4.0 valid receipts and DeepSeek provider evidence remain; historical tags and private-asset isolation unchanged.
