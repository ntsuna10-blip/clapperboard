# 拍板 Clapperboard 發行說明

## 目前公開包：v2.4.4

[v2.4.4 Release](https://github.com/ntsuna10-blip/clapperboard/releases/tag/v2.4.4) 提供精簡核心 ZIP，入口為 `CORE-INSTALL.ps1` 與 `CORE-START.cmd`。它不內附 Python runtime、外部引擎或模型權重；實際安裝可能下載相依套件並設定代理與插件整合。使用方式與可選參數見 [README](README.md)。

實際下載檔為 1,328,171 bytes，SHA-256：

```text
91d5395481c0e5359202cd17a3595408cb5990198c9427edb3c523b34d5358f7
```

這是下載內容查核，不是本次乾淨 Windows 安裝或製片驗收。包內 manifest 為 2.4.4，對應公開原碼版本檔仍為 2.4.3；範圍及差異見 [RELEASE-EVIDENCE.md](RELEASE-EVIDENCE.md)。

## 本次文件整理

研究資料收斂到既有開發紀錄目錄的八個主題，另保留已取代決策說明。歷史指令、重複驗收流水帳與內部操作識別移出公開工作樹；程式、插件、測試與授權材料保留。沒有在本次整理中建立新產品版本或重建 Release。

公開能力採逐項證據標記，不以歷史 PASS、研究數量或檔案存在代替安裝與成果。發行掃描規則僅修正與現有 loader 不一致的 schema，掃描條件不變。

## 歷史版本

版本差異見 [CHANGELOG.md](CHANGELOG.md)。早期發行包的安裝契約與已記錄的驗收仍只適用原版本；模型排序、聲音時長策略及引擎退役政策，不能直接覆蓋目前有效決策。

專案授權為 [GPL-3.0-only](LICENSE)；第三方素材、模型與引擎依各自授權使用。相關文件見 [第三方告知](THIRD_PARTY_NOTICES.md)與[原始碼提供說明](SOURCE-OFFER.md)。
