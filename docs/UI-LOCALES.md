# UI 語言目錄狀態 / UI locale status

UI 目錄位於 repository 的 web/locales/，共 1464 個鍵；zh-Hant-TW 是來源與回退語言。鍵集合、{vN} 佔位符、腳本洩漏與來源字串漂移由 tools/i18n/check.py、tools/i18n/check_client.mjs 與 tools/i18n/extract.py --check 檢查；公開 tree 的十語目錄皆為 status complete。

| 語言 | 檔案 | 狀態 |
|---|---|---|
| zh-Hant-TW | zh-Hant-TW.json | 完整（來源） |
| en | en.json | 完整 |
| zh-Hans | zh-Hans.json | 完整 |
| ja | ja.json | 完整 |
| ko | ko.json | 完整 |
| id | id.json | 完整 |
| pt-BR | pt-BR.json | 完整 |
| de | de.json | 完整 |
| ru | ru.json | 完整 |
| fr | fr.json | 完整 |

- 私有系列的角色、場景與道具標籤已改為通用文字（角色一／角色二／場景／道具／光線），十語目錄同步採用各語通用譯法。
- 產品名稱「拍板」在每個語言保持原文；其餘翻譯值依各語腳本規則檢查。
- 本 repository 不含舊畫面的私有字串；翻譯治理詞彙表詞彙以通用用語為準。
- 後端 production/ 模組的例外訊息目前只有 studio.py 進目錄，其餘模組不在本地化範圍。
