# Clapperboard 拍板 2.4.2 — Studio DeepSeek UI

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.4.2-release-20261201w.zip（114,587,974 bytes）
- SHA-256: 678e7f2dd50b85f8ec2d0030925d047f9928659bcc99af283998922840853fba

## Added

- Studio Services exposes a DeepSeek row (enable, per-call cap, credential status).
- Studio assist provider offers DeepSeek, backed by the Windows Credential Manager key.
- Ten-language catalogs regenerated with the official extractor; privacy/release gates pass.

## Reused valid evidence

- No core, provider or timeline change in this patch.
- v2.4.1 director-locked master 4420ed1425fe28f271c7765fc974081624c7b8ff3f4d81c1fd5d0302f108ed4c; 12.750s/306f; 9/9 PASS; voice pass.
- DeepSeek operation bd2d6357-abfe-47a7-aa38-ab1c48e9fb50; usage 411/352.

## Still open

- VoxCPM2 mainline llama.cpp native TTS acceptance.
- Plugin migration audit.
