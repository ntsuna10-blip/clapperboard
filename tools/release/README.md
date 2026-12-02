# tools/release — 發行工具鏈紀錄

本目錄保存早期可攜發行包的建置與驗證工具。它不等於目前核心包的完整重建入口；兩種包型與本次查核範圍見 [發行證據](../../RELEASE-EVIDENCE.md)。私人產線、建置機器路徑及部分建置輸入未公開。

## 公開內容

- build/make_snapshot.py：由 repository commit 產生確定性來源快照（固定成員順序、時間戳、行尾與壓縮參數）。
- build/locale_regen.py：由修補後來源重新產生十語 UI 目錄，保留既有譯文並套用通用標籤。
- build/build_release.py：發行包建置流程與驗證閘門的紀錄；不含私人選取清單與修補輸入。
- build/vendor_runtime.py：內附 runtime 組裝流程（PSF CPython、固定 wheels、FFmpeg 子集）。
- scan/scanner.py 與 scan/rules.json：發行包排除掃描器與公開通用規則。
- source/gpl-3.0.txt：發行包 LICENSE 使用的 GPL-3.0 全文。
- source/installer/：Install.cmd、Start.cmd、Uninstall.cmd、update.cmd 與 PowerShell/Python 安裝器原始碼。

## 未公開的建置輸入

官方 2.1.0 發行包的建置另需：

- 私人產線排除清單（private_excluded）與 payload 選取清單；
- 套用於整合樹的建置期路徑與隱私修補（release_patches.py、package_patches.py）；
- 建置機器的 runtime 來源路徑與 inputs.lock.json 雜湊鎖。

這些輸入含建置機器絕對路徑與私有製作模組名稱，因此不在公開 repository。本 repository 的應用程式碼已是套用公開發行修補後的原始碼：開發機器路徑已改為 runtime 查找，私有角色／頻道標籤已改為通用文字。重現官方 ZIP 需維護者端的私有輸入；公開 repo 不聲稱可由自身逐 byte 重建該 ZIP。

## 建置閘門（紀錄）

1. inputs.lock.json 逐 byte 比對所有工具鏈輸入，並釘住修補後來源樹摘要。
2. 套件自身通過 tools/i18n/extract.py --check、check.py、check_docs.py（有 Node 時另跑 check_client.mjs）。
3. 十語 UI 目錄完整、placeholder 一致、無私有識別字。
4. 內附 runtime 可 import mcp、pydantic、PIL、win32*、cryptography、uvicorn 等，且 ffprobe/ffmpeg 可啟動與執行 lavfi 編碼。
5. 排除掃描器 0 hits（runtime/ 視為 opaque，仍納入完整性檢查）且 MANIFEST.sha256、version.json 與 runtime/manifest.json 完整性通過。

## 可驗證的片段

本目錄的 locale_regen.py 與 make_snapshot.py 可直接在公開 tree 上執行；build_release.py 與 vendor_runtime.py 是流程紀錄，需要維護者端私有輸入才能完整重建官方發行包。


## 掃描規則相容性

規則檔的 `schema` 使用現有 `scanner.load_rules()` 接受的 `ls5-release-scan/1`。本次文件整併只對齊這個識別值，沒有更改禁止項目、例外、必要成員或完整性條件。能載入規則不代表任一 ZIP 已通過完整掃描。

公開基準另缺少 `development/release-docs`，因此 source-tree 手冊檢查受阻。缺少建置輸入時應保留限制，不用空文件或模擬收據補成通過。

既有規則仍有需要另外處理的偵測限制：本次將無害的合成文字直接交給 `re`，`dsh-reference`、`private-ipv4` 與 `remote-access-host` 的預期正例未命中，私鑰標頭對照則有命中。規則的多層逸出與適用資料需再核對；本次保留掃描條件，不宣稱僅修 schema 就已修好完整敏感資料偵測。文件變更另做有明確範圍的內容檢查，不以這個 loader 成功代替公開包驗收。
