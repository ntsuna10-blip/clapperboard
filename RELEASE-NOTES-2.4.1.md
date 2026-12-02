# 拍板 2.4.1：導演鎖定時間軸

歷史發行記錄日期：2026-12-01。以下為當時記錄的版本差異；不是本次重新安裝、製片或藝術驗收。

## 歷史包識別

- clapperboard-2.4.1-release-20261201v.zip（114,586,312 bytes）
- SHA-256: f5d1b31b685c42031903d8937d1a820a43a6a240d212c7497496e0f5d054937f

上述數字沿用原發行記錄，本次未重新下載此舊版包。完整原文可查 [固定版本來源](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/RELEASE-NOTES-2.4.1.md)；目前包與實際查核見 [發行證據](RELEASE-EVIDENCE.md)。

## 變更

- 取消以實測聲音自動延長鏡長的策略，導演計畫成為固定時間軸。
- 超出鎖定窗時回報 `AUDIO_WINDOW_OVER_PLAN`，規劃預留與配音規格判斷分開。

## 限制與後續決策

- 鎖定時間正確不等於表演、可懂度或聲音內容已合格。
- 歷史技術母帶驗收只適用其原成果，不自動授予重混或新修訂發布權。

## 相關

[變更紀錄](CHANGELOG.md) · [目前安裝指引](README.md) · [研究與工程決策](docs/development-archive/README.md)
