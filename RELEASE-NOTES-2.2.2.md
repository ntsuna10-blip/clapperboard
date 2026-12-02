# 拍板 2.2.2：同模型 CPU 路徑

歷史發行記錄日期：2026-12-01。以下為當時記錄的版本差異；不是本次重新安裝、製片或藝術驗收。

## 歷史包識別

- clapperboard-2.2.2-release-20261201s.zip（114,452,681 bytes）
- SHA-256: 111635fdc84837b6911a7ecc004a36c2fbf8ecedcd39174431bc7c600a209fcd

上述數字沿用原發行記錄，本次未重新下載此舊版包。完整原文可查 [固定版本來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/RELEASE-NOTES-2.2.2.md)；目前包與實際查核見 [發行證據](RELEASE-EVIDENCE.md)。

## 變更

- Bonsai 的 GPU 准入不足時可改走同模型 CPU 設定，模型不可執行時仍有回退。
- 沿用本地傳輸、按需載入與外部模型／runtime；當時聲音驅動鏡長策略仍有效。

## 限制與後續決策

- CPU 路徑存在不表示目前機器速度或記憶體足夠。
- 延長鏡長策略已在 2.4.1 被取代；歷史技術驗收不等於現版本藝術驗收。

## 相關

[變更紀錄](CHANGELOG.md) · [目前安裝指引](README.md) · [研究與工程決策](docs/development-archive/README.md)
