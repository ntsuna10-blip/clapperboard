# 拍板 2.4.3：選配的主線 TTS 路徑

歷史發行記錄日期：2026-12-01。以下為當時記錄的版本差異；不是本次重新安裝、製片或藝術驗收。

## 歷史包識別

- clapperboard-2.4.3-release-20261201x.zip（114,588,421 bytes）
- SHA-256: 8a4118e01df03d3afb1a7f98d6c0f24d6132d5fae03333d38a9d4a5861a21cb9

上述數字沿用原發行記錄，本次未重新下載此舊版包。完整原文可查 [固定版本來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/RELEASE-NOTES-2.4.3.md)；目前包與實際查核見 [發行證據](RELEASE-EVIDENCE.md)。

## 變更

- 加入 `LS5_VOICE_ENGINE=llama-tts` 選配路徑，傳遞角色參考音訊及確定性種子。
- 既有 Python／omni 路徑保留，調整規劃預留以符合鎖定鏡頭。

## 限制與後續決策

- 主線 TTS 為選配；新 adapter 的存在不使既有路徑自動退役。
- 原記錄中部分插件及遷移驗收尚未完成；本次未重跑聲音或安裝驗收。

## 相關

[變更紀錄](CHANGELOG.md) · [目前安裝指引](README.md) · [研究與工程決策](docs/development-archive/README.md)
