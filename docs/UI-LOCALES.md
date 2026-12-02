# UI 語系目錄

[web/locales](../web/locales/) 保留十語目錄；`zh-Hant-TW` 是來源及回退語言。基準原碼經既有工具核對為每語系 1,507 個鍵。鍵數是結構資料，不代表翻譯品質評分。

| 語系 | 目錄 |
| --- | --- |
| zh-Hant-TW | [zh-Hant-TW.json](../web/locales/zh-Hant-TW.json) |
| en | [en.json](../web/locales/en.json) |
| zh-Hans | [zh-Hans.json](../web/locales/zh-Hans.json) |
| ja | [ja.json](../web/locales/ja.json) |
| ko | [ko.json](../web/locales/ko.json) |
| id | [id.json](../web/locales/id.json) |
| pt-BR | [pt-BR.json](../web/locales/pt-BR.json) |
| de | [de.json](../web/locales/de.json) |
| ru | [ru.json](../web/locales/ru.json) |
| fr | [fr.json](../web/locales/fr.json) |

既有 `tools/i18n/extract.py --check`、`tools/i18n/check.py` 與 `tools/i18n/check_client.mjs` 檢查來源漂移、鍵集合、佔位符與部分字形限制。結構通過不等於所有語句已經母語審閱或每個畫面已實際操作。

產品名稱「拍板」保持原文，角色、場景與道具使用通用標籤。後端例外訊息的目錄涵蓋範圍以現役抽取器為準，不能由十語檔案存在推論整個後端已完成在地化。

發行手冊的十語檢查另需既有 `development/release-docs` 來源樹；公開基準缺少該輸入，不能以 UI 目錄通過代替手冊或乾淨安裝驗收。
