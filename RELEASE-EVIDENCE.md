# 發行證據與驗證範圍

本頁將實際取得的公開包、原始碼與歷史驗收分開。文件整理日期為 2026-12-02；本次未重建安裝包、執行 Windows 安裝、生成電影或操作正式發布。

## 公開基準與已取得的包

| 項目 | 本次觀察 |
| --- | --- |
| 原始碼 commit | `8ebd732b128f07b3b804e2ef8eb66c73199ebc8d` |
| 該原碼版本檔 | `production/release.json`：2.4.3 |
| Release／核心 manifest | v2.4.4／2.4.4 |
| 核心包檔名 | `clapperboard-core-2.4.4-20261201.zip` |
| 實際下載位元組 | 1,328,171 |
| 實際計算 SHA-256 | `91d5395481c0e5359202cd17a3595408cb5990198c9427edb3c523b34d5358f7` |
| ZIP 成員數 | 236 |
| manifest 來源 | `source_commit=8ebd732` |
| 隨包 runtime／模型／第三方元件 | manifest 均宣告未內附 |
| 安裝與啟動入口 | `CORE-INSTALL.ps1`、`CORE-START.cmd` |

來源：[v2.4.4 Release](https://github.com/ntsuna10-blip/clapperboard/releases/tag/v2.4.4)、[實際下載檔](https://github.com/ntsuna10-blip/clapperboard/releases/download/v2.4.4/clapperboard-core-2.4.4-20261201.zip)、[固定原碼版本檔](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/release.json)。

**VERIFIED：僅限上述下載內容與摘要核對。** 版本檔差異已記錄，未以文件編輯改掉版本程式。manifest 的來源欄位是包內宣告；本頁不把它升格為每個成員與完整公開樹逐位元相等的證明。

## 安裝腳本的可確認行為

本次以唯讀方式檢查包內安裝、啟動及插件腳本，沒有執行：

- 核心包需要 Python 3.10 以上版本。缺少時可經確認下載官方 Python；相依套件由 `requirements-lock.txt` 安裝，可能需要網路。
- 找到 Node 且未指定 `-SkipAgents` 時，安裝器會執行包內代理整合腳本；代理工具的存在不代表各代理已完成正式端到端驗收。
- 安裝器會嘗試呼叫插件部署腳本。雖然程式引用 `$SkipPlugins`，目前參數列沒有宣告同名開關；README 不將它列為可用選項。
- `CORE-START.cmd` 在缺少安裝紀錄時呼叫安裝器，再啟動 Studio。

早期可攜包的 `Install.cmd`、內附 runtime 及離線安裝條件仍保留為歷史記錄，不能套用到這個核心 ZIP。

## 本次文件變更的驗證界線

研究目錄沿用既有 `docs/development-archive`、索引、驗證器與測試。公開文件只新增或修正結論、來源、導航與適用範圍；核心、插件、模型、排程及製片設定維持原樣。

既有發行掃描器接受 `ls5-release-scan/1`，原規則檔卻使用不同 schema。本次只將規則檔的 schema 對齊現有 loader，沒有修改任何掃描條件、白名單或必要成員；規則可讀不等於完整安裝包通過檢查。

文件檢查的精確命令與差異隨本次變更審查。可重跑入口：

```text
python tools/check_development_archive.py
python tools/i18n/extract.py --check
python tools/i18n/check.py
node tools/i18n/check_client.mjs
python -m pytest tests/test_development_archive.py tests/test_public_surfaces.py -q
```

最後一項需要既有測試依賴；不能以靜態文件掃描代稱 pytest 已通過。公開基準缺少 `development/release-docs` 來源，既有 `check_docs` 因此受阻；Linux 也不具備 Windows 安裝與 `msvcrt` 執行環境。這些限制不能由文件整併消除。

## 歷史驗收與未驗事項

早期版本保存過插件、安裝／更新、修復、聲音及技術母帶驗收記錄。原文已完整備存；公開研究保留有效結論及固定 commit 來源。這些紀錄不證明現在的安裝、全路由、自主製片、長期可靠性或藝術品質。

本次未取得完整私人工作樹、全量對話匯出、Windows 安裝收據與正式母帶。程式存在標為 IMPLEMENTED；只成立部分者標為 PARTIAL；無足夠證據者標為 UNKNOWN。文件整理沒有解除人工暫停、退役限制或發布門檻。

## 授權材料

專案採 [GPL-3.0-only](LICENSE)。[第三方告知](THIRD_PARTY_NOTICES.md)、[第三方清單](THIRD_PARTY_LICENSES.json)、[歷史與第三方授權全文](LICENSES/)及 [對應原始碼提供說明](SOURCE-OFFER.md) 原樣保留。核心包未內附 runtime 的事實不撤回既往實際散布包的授權義務。

另見 [變更紀錄](CHANGELOG.md)、[測試說明](tests/README.md)與[研究證據定義](docs/development-archive/README.md)。
