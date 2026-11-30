# Clapperboard 拍板 2.4.0 — DeepSeek Formal Provider

Release date: 2026-12-01（Asia/Taipei）

## Download

- clapperboard-2.4.0-release-20261201u.zip（114,586,092 bytes）
- SHA-256: 19695045f96490101f10e4fac1213f2122f702b20437e201a5877fea8c6311e2

## Added

- DeepSeek OpenAI-compatible provider: shot_assist, new-work production and Windows scheduled entry share the same provider route.
- API key is stored only in Windows Credential Manager target Clapperboard/DeepSeek/APIKey; it never enters source, prompts, logs or GitHub.
- AI-director provider routing can use deepseek-flash; Bonsai 2.5 27B PTQ1_0 MTP and Qwen3.5-4B remain available.

## Verified formal call

- Minimal non-thinking call: model deepseek-flash, reasoning_effort none, usage 9 input / 1 output, response 43b92286-be35-4326-9a70-2be80968efb6.
- Formal packaged schedule: tools/Scheduled-Production.cmd --new-work-provider deepseek --shots 3.
- Job nw-20261130-104752-425e4b; operation c4705232-e56d-4fb4-a7cf-6165174b5ba9; usage 411/392; response 57f416b3-4a76-411e-a51c-144ec39a930a.
- Master a397b20b6fc38d551017de9e20e4fcd0dcbaccde6dff424516b47181baa53074; 11.25s / 270 frames / 1080x1920 / AAC 48kHz mono; delivery verdict 9/9 PASS; voice pass.

## Known limitation

- The formal sample still used the previous max(plan, dialogue-window) timeline: planned 56/69/69 frames, delivered 90/90/90. The new director-locked, voice-adapts-to-picture rule is not yet enforced; this remains a P0 defect.
- Studio services dialog does not yet expose a DeepSeek row; the secure credential window plus provider/CLI/scheduled route are operational.

## Preserved

- Historical releases/tags 2.2.0–2.3.0 and prior masters remain; no private assets, weights, keys or channel data are published.
