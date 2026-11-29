# 拍板插件 SDK 與契約（最小版）

本檔是 `ls5-plugin/1` 的對外說明；實作在 `production/plugin_registry.py`（生命週期）與 `production/plugin_host.py`（隔離執行）。

## 1. 套件結構

```
<plugin>/
  manifest.json     必填
  adapter.py        執行型插件（kind=capability-adapter）的 entry
  workflows/…       資料型插件的內容（可選）
  README.md         可選
```

產生範本：

```powershell
.\ .venv\Scripts\python.exe -m production.plugin_registry --data-dir <data> scaffold --out <dir> --id demo.my-plugin --kind capability-adapter
```

## 2. Manifest 必填欄位

| 欄位 | 說明 |
|---|---|
| `schema` | 固定 `ls5-plugin/1` |
| `id` | `[a-z0-9][a-z0-9._-]{1,63}` |
| `version` | 語意化版本 `x.y.z` |
| `name`／`author`／`license` | 非空；授權保留原授權 |
| `source` | `{kind, path|url, sha256?}`；`sha256` 供外部索引記錄上游產物 |
| `kind` | `workflow-template`／`model-pack`／`capability-adapter`／`ui-pack`／`skill-pack` |
| `compat.core_min` | 相容的核心版本下限 |
| `settings.schema` | JSON Schema 子集（type／enum／properties），驅動 Studio 自動表單 |
| `permissions` | `fs`／`net`／`exec` 布林；預設全 false |
| `capabilities` | 提供的 capability id 清單 |

執行型插件另需：`entry`（相對 `.py`）、`protocol`（`stdin-json/1`）、`resources.timeout_s`、`failure_class`、可選 `resume`／`alternatives`。

## 3. 生命週期

`install`（目錄或 ZIP；ZIP 需外部 `expected_sha256`）→ `enable`／`disable` → `rollback`（回到前一版）→ `remove`。
狀態存 `<data>/plugins/state.json`（原子替換）；版本檔在 `<data>/plugins/<id>/versions/<version>/`。

## 4. 執行契約（執行型）

- 核心以子程序啟動 `entry`，送一筆 JSON 到 stdin，讀一筆 JSON 自 stdout。
- 子程序環境只保留 `PATH`／`SYSTEMROOT`／`TEMP`／`TMP`／`PYTHONIOENCODING`／`PYTHONUTF8`；**不傳憑證**。
- 失敗分類：`timeout`／`nonzero_exit`／`protocol_error`／`oversized_response`／`spawn_error`。
- 這些是程序隔離，不是完整沙箱；插件不得寫正式資料庫，正式成果只由核心提交。

## 5. 信任與安全

- 只接受明確來源；ZIP 安裝以呼叫端提供的 `expected_sha256` 驗證（manifest 不能包含自身封存的雜湊）。
- 拒絕路徑穿越、未知 kind、非法 id／版本、未宣告 entry 的 adapter。
- 未簽章索引與 GitHub 自動下載尚未實作；在那之前只支援本機手動來源。
## 6. 派送與回退（production/plugin_dispatch.py）

製片階段要讓插件可選時，呼叫：

```python
from production import plugin_dispatch
result = plugin_dispatch.dispatch(data_dir, "gen.comfy_flux3_image", request, core_fallback)
```

- 以 `select_plugin` 選路；沒有插件時直接走 `core_fallback`。
- 有插件時在隔離宿主執行，最多 2 次；失敗（逾時／非零退出／協定錯誤）即回退核心並記錄 `last_outcome`。
- 正式成果仍只由核心提交；插件只回傳資料。
## 7. 發布前檢查

```powershell
.\ .venv\Scripts\python.exe -m production.plugin_registry --data-dir <data> check-distribution --plugin <dir>
```

- 授權必須在允許清單（GPL／MIT／Apache／BSD／MPL／CC／OFL）。
- 拒絕私人影音與專案檔（`.blend`／`.wav`／`.mp4`／`.psd`／金鑰檔等）。
- 拒絕文字檔中的憑證樣式（api_key／password／private key 等）。
- 回傳 `{ok, problems}`；有問題即不得發布。
