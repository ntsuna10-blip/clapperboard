# 公開測試套件

公開樹包含單元、契約、整合與部分瀏覽器／製片驗收工具。不同案例需要不同環境；檔案存在不表示在沒有 Windows、引擎、模型或授權服務的主機都會執行或自動跳過。

## 執行

依目前 Python 版本與平台使用 [requirements-dev.txt](../requirements-dev.txt) 的既有依賴。Windows 的一般入口為：

```powershell
py -3.14 -X utf8 -m venv .venv
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -X utf8 -B -m pytest tests -q
```

不要把缺少測試依賴、collection error 或未執行案例記成通過。文件相關的既有檢查可分開執行：

```text
python tools/check_development_archive.py
python tools/i18n/extract.py --check
python tools/i18n/check.py
node tools/i18n/check_client.mjs
python -m pytest tests/test_development_archive.py tests/test_public_surfaces.py -q
```

## 環境與證據範圍

- `msvcrt`、Windows 安裝與系統整合需要對應平台；Linux 失敗不會自動證明 Windows 產品回歸。
- 瀏覽器案例需要 Playwright 與適用瀏覽器。公開樹已有 `tools/acceptance_smoke.py`，但不含所有私人故事、產線與歷史收據。
- 引擎、模型及服務不由測試檔案自動提供。需要實際環境的案例應記錄其准入、跳過或失敗原因。
- Archive 檢查器核對結構、證據位置、commit 日期、連結與公開範圍；它不驗證文章藝術判斷，也不替代端到端製片。
- `tools/i18n/check_docs.py` 另需既有 `development/release-docs` 來源樹；目前公開基準缺少該輸入。
- 歷史開發環境驗收不等於乾淨 Windows 驗收；替身契約測試不等於正式影片成功。

本次文件變更的實際結果與受阻項目見 [發行證據](../RELEASE-EVIDENCE.md)及變更審查收據。只對已改動邊界執行必要回歸，不為增加測試總數重跑昂貴製片。
