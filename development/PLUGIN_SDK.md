# 拍板插件 SDK 與契約（最小版）

本檔是 `ls5-plugin/1` 的對外說明；實作在 [production/plugin_registry.py](../production/plugin_registry.py)（生命週期）與 [production/plugin_host.py](../production/plugin_host.py)（隔離執行）。

公開原始碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`（2026-11-30）；文件整理：2026-12-02。下列命令在儲存庫根目錄、已配置相依套件的 Python 環境執行；`<data>`、`<dir>` 請換成自己的資料與套件目錄。文件核對不等於本次已完成插件或引擎驗收。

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
python -m production.plugin_registry --data-dir <data> scaffold --out <dir> --id demo.my-plugin --kind capability-adapter
```

## 2. Manifest 欄位與必填邊界

| 欄位 | 說明 |
|---|---|
| `schema` | 固定 `ls5-plugin/1` |
| `id` | `[a-z0-9][a-z0-9._-]{1,63}` |
| `version` | 語意化版本 `x.y.z` |
| `name`／`author`／`license` | 非空；授權保留原授權 |
| `source` | 必須有字串 `kind`；來源可另帶 `path`／`url`，`sha256` 若提供須為 64 位小寫十六進位 |
| `kind` | `workflow-template`／`model-pack`／`capability-adapter`／`ui-pack`／`skill-pack` |
| `compat.core_min` | 相容的核心版本下限；另可用可選的 `requires_core`／`contracts` 宣告版本範圍 |
| `settings.schema` | JSON Schema 子集（type／enum／properties），驅動 Studio 自動表單 |
| `permissions` | `fs`／`net`／`exec` 布林；預設全 false |
| `capabilities` | 提供的 capability id 清單 |

`schema`、`id`、`version`、`name`、`author`、`license`、`source`、`kind` 是驗證器要求的基本欄位。`compat`、`settings`、`permissions`、`capabilities` 省略時依實作套用空值或預設；不要把空白能力清單當作已有可派送能力。

執行型插件必須有 `entry`（包內相對 `.py`）；`protocol` 只接受 `stdin-json/1`，省略時使用此值。範本另列 `resources.timeout_s` 與 `failure_class`；可選 `resume`／`alternatives`／`idempotent`。只有明確宣告 `idempotent=true`，逾時後才具備有界重試資格。

資源契約使用可選 `requires.vram_gib` 與 `resources.max_mem_mb`，由 [plugin_resources](../production/plugin_resources.py) 解析宣告與量測下限；正式呼叫端可對缺少契約拒絕執行。`platform`、`requires_core`、`contracts` 與相依規劃仍須通過既有相容性檢查，欄位被接受不代表該環境可執行。

## 3. 生命週期

`install`（目錄或 ZIP；Python API 可提供外部 `expected_sha256`）→ `enable`／`disable` → `rollback`（回到前一版）→ `remove`。
狀態存 `<data>/plugins/state.json`（原子替換）；版本檔在 `<data>/plugins/<id>/versions/<version>/`。

## 4. 執行契約（執行型）

- 核心以子程序啟動 `entry`，送一筆 JSON 到 stdin，讀一筆 JSON 自 stdout。
- 子程序環境只保留 `PATH`／`SYSTEMROOT`／`TEMP`／`TMP`／`PYTHONIOENCODING`／`PYTHONUTF8`；**不傳憑證**。
- 失敗分類：`timeout`／`nonzero_exit`／`protocol_error`／`oversized_response`／`spawn_error`。
- 這些是程序隔離，不是完整沙箱；插件不得寫正式資料庫，正式成果只由核心提交。

## 5. 信任與安全

- 只使用明確可信來源；本機 `install` 的 `expected_sha256` 是可選參數，提供時會核對。`download` 與 `install-index` 路徑會以外部 SHA-256 釘選驗證；manifest 不能以自身封存的自含雜湊取代外部釘選。
- 拒絕路徑穿越、未知 kind、非法 id／版本、未宣告 entry 的 adapter。
- 目前有明確指定 URL 與 SHA-256 的 `download`，以及可信本機索引的 `install-index` 入口；不應再寫成「僅支援本機來源」。公開來源應使用 HTTPS；雜湊驗證與發布者簽章是不同事情，不可把成功下載推論成來源已受信任。

## 6. 派送與回退（production/plugin_dispatch.py）

製片階段要讓插件可選時，呼叫：

```python
from production import plugin_dispatch
result = plugin_dispatch.dispatch(data_dir, "gen.npr_illustration", request, core_fallback)
```

- 由能力解析器提供確定性候選順序，保留既有 `select_plugin` 相容路徑；沒有可用插件時呼叫 `core_fallback`。
- 每個候選最多 2 次；`spawn_error` 可重試一次，`timeout` 只在 manifest 明確宣告 `idempotent=true` 時可重試。`nonzero_exit`／`protocol_error`／`oversized_response` 不盲目重送同一請求。
- 只有已確認尚未送達 adapter 的 `spawn_error`／前置 `plugin_error`，才可轉往下一個相容候選；可能已產生副作用的失敗不嘗試另一插件。`LS5_CAPABILITY_FALLBACK=0` 可關閉額外候選嘗試。
- 結果與失敗會記錄 `last_outcome`；候選耗盡，或因可能已送達的失敗而停止候選鏈後，呼叫一次核心 callback。callback 可以依呼叫端政策拒絕執行，不能假定每條路徑都允許換引擎。
- 正式成果仍只由核心提交；插件只回傳資料。特定舊 capability／plugin ID 的退役狀態以能力目錄為準，不能從歷史測試未使用某引擎推導全域禁令。

## 7. 發布前檢查

```powershell
python -m production.plugin_registry --data-dir <data> check-distribution --plugin <dir>
```

- 授權必須在允許清單（GPL／MIT／Apache／BSD／MPL／CC／OFL）。
- 拒絕私人影音與專案檔（`.blend`／`.wav`／`.mp4`／`.psd`／金鑰檔等）。
- 拒絕文字檔中的憑證樣式（api_key／password／private key 等）。
- 回傳 `{ok, problems}`；有問題即不得發布。

## 8. L0/L1 資料型內容插件（免程式碼）

`kind` 為 `skill-pack`／`workflow-template`／`model-pack`／`ui-pack` 且
`permissions.exec=false`、無 `entry` 的插件是純資料包：核心只讀 JSON 資產，不匯入也不執行插件碼。
不新增 kind 或 level 欄位。

Manifest 可選 `data` 區塊（additive，仍是 `ls5-plugin/1`）：

```json
"data": {
  "assets": [
    {"path": "style/example-style.json",
     "role": "style_profile",
     "media_type": "application/json",
     "schema": "ls5-style-profile/1",
     "selector": "example-style",
     "sha256": "<optional-64-lowercase-hex-digest>"}
  ]
}
```

- `path` 必須是包內相對 `.json`（不得逃逸）；`role` 為消費端宣告的角色；`sha256` 有宣告就強制比對；
  同一 `role`＋`selector` 不得重複。檔案存在性與 digest 在讀取時驗證，安裝不讀未使用的內容。
- 讀取 API（唯讀；`production/plugin_registry.py`）：`data_assets(data_dir, capability?)` 盤點資料包、
  `load_pack(data_dir, plugin_id, relative_path)` 讀單一資產、`resolve_content(data_dir, capability, role, selector?)`
  依 registry 既有選路（鎖定→priority→id）解析角色內容並回傳 `ls5-content-pack/1`
  （plugin／version／kind／license／asset／sha256／manifest_sha256／canonical digest／data）。
- 失敗策略：找不到內容＝消費端 no-op；停用／退役／不相容／可執行插件＝跳過並記原因；
  已選中的包在 license／版本一致性／digest／角色 schema 不符時 fail closed（`ContentPackError`）。
- 目前消費端：`tools/new_work_production.py` 的 `stage_story`。故事 spec 沒有 `style` 時，以
  capability `content.style-profiles`、role `style_profile` 取得內容，寫入同一個
  `production/director_bridge.DirectorPlan`（`creative_binding` 再編譯成 KEYFRAMES／CLIPS 的
  `params.creative`）。明確的使用者／故事 style（含 series reuse）永遠優先，且不讀資料包。
  來源寫入 `<run>/inputs/content_source.json` 與收據 `content_source`（`ls5-content-source/1`）；
  沒有套用資料包時，director plan 與 creative request 與原本位元相同。
- 向後相容：沒有 `data` 區塊的既有資料包（例如 `content.ls5-core` 1.0.0）以 shipped 佈局
  `style/<selector>.json` 搭配設定 `style` 解析，不需要重新打包。

## 9. 生成媒體輸出契約（可選 `output`，additive）

manifest 可選宣告 `output`（仍是 `ls5-plugin/1`，沒有 schema 版本 bump），描述 adapter 回覆與
生成媒體的欄位。**沒有宣告時，manifest 驗證、dispatch 與 output-sanity gate 的行為與舊版完全
相同**；已安裝的舊 manifest 不需要重新打包。

```json
"output": {
  "type": "object",
  "required": ["ok", "wav", "sample_rate", "samples", "sha256"],
  "properties": {
    "ok":          {"type": "boolean"},
    "wav":         {"type": "string"},
    "sample_rate": {"type": "integer", "enum": [48000]},
    "rate":        {"type": "integer", "enum": [48000]},
    "channels":    {"type": "integer", "enum": [1]},
    "format":      {"type": "string",  "enum": ["wav"]},
    "samples":     {"type": "integer"},
    "sha256":      {"type": "string"}
  }
}
```

- **安裝期**（`validate_manifest`）：schema 子集仍是 `type`／`required`／`properties`／`items`／
  `enum`；生成媒體欄位另有語意檢查：`sample_rate`／`rate`／`channels`／`samples` 必須 integer、
  `format`／`wav`／`sha256` 必須 string；enum 型別須與 type 一致；rate enum 1000–1,000,000、
  channels enum 1–64、samples 正整數；`sample_rate` 與 `rate` 同時宣告 enum 時必須相同。
- **回覆期**（`plugin_registry.run`／capability dispatch）：`output` 存在時驗證 adapter 回覆的
  required／properties／enum；違反記 `protocol_error`，不會把同一 request 再送一次。
- **生成檔案期**（`production/output_sanity.evaluate_voice_prep`）：`output` 存在時，宣告的
  `sample_rate`／`rate` enum 需同時包含回覆值與 WAV header rate；`channels` enum 需包含 WAV
  聲道；`format` enum 需包含實際容器（目前 gate 量測 WAV）。不符即 hard
  `AUDIO_REPLY_CONTRACT_VIOLATION`；required 缺欄位即 `AUDIO_REPLY_CONTRACT_MISSING`。gate 證據
  新增 additive `manifest.declared`。沒有 `output` 時只記 advisory
  `AUDIO_MANIFEST_CONTRACT_ABSENT`，其餘輸出與舊版逐位元相同（見
  [現有 output 契約測試](../tests/test_manifest_output_contract.py)）。
- 範例：`plugins-work/voice-voxcpm2-v1.1.1/manifest.json`（48 kHz／mono／WAV）。

## 10. 回滾

`rollback(plugin_id)` 會把 `current`／`previous` 交換，並讀取目標版本目錄的 manifest 還原
state 中的 manifest（版本／能力／settings schema 回到該版）；目標版本 manifest 缺失或身分不符
時 fail closed、不改 state。


## 11. 主題與驗證依據

- [插件契約與執行環境](../docs/development-archive/entries/03-plugin-and-runtime.md)
- [導演意圖與創作採納](../docs/development-archive/entries/04-director-intelligence.md)
- [品質、局部修復與可靠性證據](../docs/development-archive/entries/07-quality-and-reliability.md)
- [插件作者歷史驗收摘要](PLUGIN-AUTHORING-ACCEPTANCE.md)
- 現有測試：[安裝交易](../tests/test_plugin_install_tx.py)、[能力派送](../tests/test_plugin_dispatch.py)、[能力候選](../tests/test_capability_discovery.py)、[媒體輸出契約](../tests/test_manifest_output_contract.py)、[硬體資源契約](../tests/test_plugin_resources.py)。這些是目前可核對的測試檔，不是本次已取得的通過結果。
