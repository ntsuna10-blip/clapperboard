# Clapperboard 拍板 2.4.3 — Mainline VoxCPM2 Formal Voice

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.4.3-release-20261201x.zip（114,588,421 bytes）
- SHA-256: 8a4118e01df03d3afb1a7f98d6c0f24d6132d5fae03333d38a9d4a5861a21cb9

## Added

- Optional mainline ggml-org llama-tts voice path (LS5_VOICE_ENGINE=llama-tts) using the official HF VoxCPM2 converted GGUF.
- Role reference audio and deterministic seed are passed to the mainline TTS; Python/omni remains available as fallback.
- Director planning reserve adjusted for locked-shot fit; no shot extension.

## Formal packaged run

- Job nw-20261130-114008-87ec05; operation b40cd15c-c9e0-4d83-88ce-d02a210d4ae1.
- Model deepseek-flash; usage 411/326; response 5fdad177-20b1-4052-9b5a-27b94d850c10.
- Master 5ed75de618261b03c6d62764b158614afe00f231d4b4d67014714aa8e904c773; 10.792s/259 frames/1080x1920; 9/9 PASS; voice pass.
- Director-locked 78/95/86 frames; no extension.

## Still open

- The optional voice.voxcpm2-mainline plugin is validated locally but not bundled as a second public plugin.
- DSH MCP bridge still requires a host restart to load; it remains read-only.
- Plugin migration audit is not complete.
