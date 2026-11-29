# 開發紀錄與技術檔案

這裡整理拍板（LS5）在插件架構、產線可靠性、交付、在地化與退役收斂上的工程決策，重點是留下**可核對的長期記憶**：問題是什麼、原則怎麼定、試過什麼失敗、最後採用什麼、證據在哪一行。

這是**選用補充閱讀**，只放在 GitHub repository。它不是安裝、下載、建立專案或使用工作室的前置條件；也不進入軟體發行包、教學資料、`web/locales/` 目錄或任何應用程式介面。

## 條目索引

| # | 條目 | 分類 | 狀態 | 一句話 |
| --- | --- | --- | --- | --- |
| 01 | [插件宿主隔離與失敗分類](entries/01-plugin-host-isolation.md) | 已採用 | 現役 | 插件在獨立行程以一次 JSON 收送執行，失敗先分類再回退。 |
| 02 | [插件安裝交易、跨程序鎖與相容性解析](entries/02-plugin-install-pipeline.md) | 已採用 | 現役 | 安裝先驗證再寫入，跨程序鎖與離線相容性解析避免半套版本。 |
| 03 | [能力派送：插件優先與有界核心回退](entries/03-plugin-dispatch-fallback.md) | 已採用 | 現役 | 只有證明未送達的失敗才重試，其餘直接回退，避免重複副作用。 |
| 04 | [產物版本、鎖定與寫入圍籬](entries/04-artifact-write-fence.md) | 已採用 | 現役 | 人類鎖定與採用不被自動重算覆寫，過期寫入回 409。 |
| 05 | [對白窗口：凍結 cue 與鏡頭容量](entries/05-dialogue-window.md) | 已採用 | 現役 | 凍結窗保留給舊收據，新 take 改用鏡頭容量減邊距。 |
| 06 | [無 Studio 的排程製片鏈](entries/06-scheduled-production.md) | 已採用 | 現役 | 七階段 runner 從唯讀來源驗證到可播放母帶，失敗不留半成品。 |
| 07 | [十語系目錄管線](entries/07-i18n-pipeline.md) | 已採用 | 現役 | 目錄由程式碼抽取、檢查對等與語言洩漏，缺鍵回退來源語。 |
| 08 | [發行身分、授權與公開表面](entries/08-release-identity-licensing.md) | 已採用 | 現役 | 發行身分單一來源；GPL 全文與第三方告知以測試固定。 |
| 09 | [內容定址的正規化片段快取](entries/09-segment-cache.md) | 實測 | 選用 | 以內容鍵重用已驗片段，命中後重驗，壞檔只重編該段。 |
| 10 | [確定性選模與自適應路由](entries/10-model-selection-routing.md) | 實測 | 選用 | 只依已量測特徵選模；路由與額度預設關閉、預設零額度。 |
| 11 | [舊引擎與能力的退役收斂](entries/11-retired-engine-capabilities.md) | 已退役 | 已退役 | 退役是狀態不是刪除；舊收據可讀，不得重開為新入口。 |
| 12 | [研究與候選能力的隔離](entries/12-research-isolation.md) | 研究 | 隔離 | 研究與候選不得為正式、不得自動下載或啟用。 |

## 分類定義

| 分類 | 意義 |
| --- | --- |
| 已採用（adopted） | 已進入預設產線或正式介面，且目前仍在服役。 |
| 實測（tested） | 已實作並有自動化測試，但預設關閉或只在特定路徑啟用。 |
| 已退役（retired） | 已停止使用，只保留讀取歷史收據與對照紀錄。 |
| 研究（research） | 研究原型或隔離候選，不得進入正式路徑。 |

## 機器可讀索引

[INDEX.json](INDEX.json) 是版本化索引（schema `ls5-development-archive/1`），包含每則條目的分類、狀態、驗證日期、commit、證據位置與英文摘要。GitHub 搜尋與外部工具可直接讀取；人看的內容在各條目的 Markdown。

每則條目都有繁體中文正文與 `English summary` 一節。

## 驗證方式

在 repository 根目錄執行：

```powershell
.\.venv\Scripts\python.exe tools/check_development_archive.py
```

檢查項目：

- `INDEX.json` schema、版本與欄位；條目數 8 至 12，id 與路徑唯一。
- 每條只能使用 `research`、`tested`、`adopted`、`retired` 四種分類，且狀態與分類對應。
- 每條 Markdown 存在，且標題、必要章節、`English summary` 與索引中的證據字串都對得上。
- 每個證據 `path:line` 的檔案存在、行號在檔案範圍內；每個 commit 存在於目前歷史。
- 驗證日期必須等於至少一個引用 commit 的提交日期（不在 git 環境時降級為警告）。
- Markdown 連結：相對連結必須解析到存在的檔案；外部連結只接受 `https://`。
- 隱私掃描：不得出現磁碟機路徑、`.local` 路徑、權杖樣式、私有品牌字樣或本機位址。
- 散布守門：執行期程式與資產（`web/`、`studio.py`、`server.py`、`onboarding.py`）不得引用本目錄。

同一檢查也由 `tests/test_development_archive.py` 在測試套件中執行。

## 維護規則

- 條目上限 12 則；新增前先確認它是否已有既有條目可補強，避免近似重複。
- 每則必須有可核對的檔案行號或 commit。私有路徑、私人素材、角色資產、金鑰、頻道資料與內部工作紀錄不得寫入。
- 日期只在文件或 commit 支持時填寫；沒有來源就不填。不寫未經驗證的完成率、耗時或母帶數字。
- 區分研究、實測、已採用與已退役；已退役條目保留原因與限制，不重新包裝成新功能。
- 引用第三方元件時保留其授權、權利人與官方來源；不重製第三方程式碼或全文。
- 本目錄不新增應用程式 JSON、locale 鍵、教學資料或介面連結；與軟體功能的接點只在一般文件。

## 散布邊界

本目錄是 GitHub 專用文件，不是軟體發行包的內容。以 2026-11-29 的基線核對：repository 內沒有任何封裝或發行選取程式會讀取 `docs/development-archive/`；執行期程式的靜態資源對照表與語系目錄也沒有引用這裡。

日後的發行建置若加入 `BUILD.json` 或封裝清單，必須把 `docs/development-archive/` 列為排除項目，並在排除清單中留下記錄。`tools/check_development_archive.py` 的散布守門會在看到執行期引用時失敗，避免這裡的內容被誤打包。

## 授權與第三方

本 repository 的程式碼與文件為 GPL-3.0-only，Copyright © 2026 林宏達，全文見 [LICENSE](../../LICENSE)。第三方元件的授權、權利人、官方來源與散布狀態見 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)、[THIRD_PARTY_LICENSES.json](../../THIRD_PARTY_LICENSES.json) 與 [LICENSES/](../../LICENSES/)。條目中提到的第三方元件只做設計或來源記錄，未重製其程式碼、模型權重或素材。

## 相關文件

- [repository 入口](../../README.md)
- [插件 SDK 契約](../../development/PLUGIN_SDK.md)
- [影片管線](../../development/FILM_PIPELINE.md)
- [UI 語言目錄狀態](../../docs/UI-LOCALES.md)

