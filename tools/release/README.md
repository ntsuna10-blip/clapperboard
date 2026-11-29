# tools/release — 發行工具鏈紀錄

本目錄是拍板可攜發行包的發行工程紀錄。它描述公開 2.1.0 發行包的建置契約；其中與私人產線、建置機器路徑有關的輸入不公開。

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
