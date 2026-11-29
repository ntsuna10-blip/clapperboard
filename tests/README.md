# 公開測試套件 / Public test suite

本目錄是公開 repository 的測試套件。完整的內部測試包含需要私有產線模組、私有故事素材、外部插件套件、私人資料庫或內部驗收工具（100 輪 Studio UI smoke、new-work runner、creative A/B）的個案，那些個案不在此 repository 發布。

執行（在 repository 根目錄，需 64 位元 CPython 3.14）：

    py -3.14 -X utf8 -m venv .venv
    .\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements-dev.txt
    .\.venv\Scripts\python.exe -X utf8 -B -m pytest tests -q

- 瀏覽器案例（Playwright）需要本機 Chrome 與 Playwright 瀏覽器，不在一般 CI 執行。
- 需要模型、ComfyUI 或外部服務的案例會跳過或要求本機環境；公開 tree 不包含模型與外部引擎。
- 內部 100 輪 Studio UI smoke 驗收框架與其候選證據不屬於公開 tree；發行說明的驗證範圍以 dev-env（非乾淨 Windows）註記，不得宣稱乾淨 Windows 通關。
- 開發紀錄驗證測試（test_development_archive.py）在沒有 git 歷史的目錄只會跳過 commit 日期核對；在公開 git repository 中，內部 commit 會以來源註記警告表示。
