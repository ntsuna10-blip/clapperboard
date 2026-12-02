# 拍板 2.2.1：本機模型順序與資源准入

歷史發行記錄日期：2026-12-01。以下為當時記錄的版本差異；不是本次重新安裝、製片或藝術驗收。

## 歷史包識別

- clapperboard-2.2.1-release-20261201r.zip（114,448,223 bytes）
- SHA-256: ddd0587248a3df6b05b392ffd4c69a21833c2b10ae7210f4a8ba2a4de7f39f81

上述數字沿用原發行記錄，本次未重新下載此舊版包。完整原文可查 [固定版本來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/RELEASE-NOTES-2.2.1.md)；目前包與實際查核見 [發行證據](RELEASE-EVIDENCE.md)。

## 變更

- 歷史設定以 Bonsai 為優先、Qwen 為相容回退，仍受硬體准入控制。
- 更新 Qwen 資源宣告；歷史執行記錄顯示 Bonsai 資源不足時可能實際選到回退模型。

## 限制與後續決策

- 設定中的首選模型與實際執行模型要分開記錄。
- 單一硬體量測不是所有模型版本或設備的需求保證；本次未重跑該版本。

## 相關

[變更紀錄](CHANGELOG.md) · [目前安裝指引](README.md) · [研究與工程決策](docs/development-archive/README.md)
