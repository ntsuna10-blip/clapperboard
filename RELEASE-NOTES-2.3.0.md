# 拍板 2.3.0：安裝後的本機排程入口

歷史發行記錄日期：2026-12-01。以下為當時記錄的版本差異；不是本次重新安裝、製片或藝術驗收。

## 歷史包識別

- clapperboard-2.3.0-release-20261201t.zip（114,584,481 bytes）
- SHA-256: 3bf68e2831233e7e1bc8ed85f0e485e6af38357ba45a70ac7c49b67e24952f25

上述數字沿用原發行記錄，本次未重新下載此舊版包。完整原文可查 [固定版本來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/RELEASE-NOTES-2.3.0.md)；目前包與實際查核見 [發行證據](RELEASE-EVIDENCE.md)。

## 變更

- 修正當時可攜包 `tools/Scheduled-Production.cmd` 尋找 runtime、資料與插件的方式。
- 納入 scheduled、daily、new-work、series state 及導演橋接所需來源。

## 限制與後續決策

- 此說明適用當時內附 runtime 的包型，不直接適用 2.4.4 核心包。
- 排程入口存在不表示已建立、啟用排程或取得自主製作授權。

## 相關

[變更紀錄](CHANGELOG.md) · [目前安裝指引](README.md) · [研究與工程決策](docs/development-archive/README.md)
