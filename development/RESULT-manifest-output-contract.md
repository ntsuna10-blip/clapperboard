# RESULT-manifest-output-contract｜manifest 生成媒體 output 契約（可選、additive）

- 日期：2026-11-30（Asia/Taipei）
- 工作樹：`<integrated-worktree>`（分支 `<internal-branch>`）
- 基線：`7ba9bef`（clean；P1–P5、S2 已落地；S1 output-sanity gate 已存在，但 shipped voice manifest
  未宣告 `output`，S1 文件 §7 明列為 follow-up）
- 實作 commit：`d44a8b0`（本文件接續的 docs commit）
- 範圍：`ls5-plugin/1` manifest 的可選 `output` 區塊＋voice output-sanity gate 的消費／強制；
  `voice.voxcpm2` 1.1.1 staging manifest 宣告 48000 Hz。
- 性質：契約接線／驗證／測試／staging manifest；沒有新 kind、新 capability、新依賴、DB、表或服務；
  無正式資料寫入、無 release／publish。
- 邊界：不改 delivery verdict、四軌判定、plugin host 隔離、既有 creative／content pack 路徑。

## 1. 結論

manifest `output` 一直是選填的 JSON-Schema 子集（`plugin_registry.validate_manifest`／
`plugin_registry.run` 的 reply 驗證），但 shipped voice manifest 沒有宣告，且安裝期沒有媒體語意
驗證、gate 也只讀 `required` 與 `sample_rate.enum`。本切片補齊：

1. **manifest schema（additive）**：安裝時除原本的 JSON-Schema 子集外，驗證生成媒體欄位的語意
   （`sample_rate`／`rate`／`channels`／`samples` 必須 integer、`format`／`wav`／`sha256`
   必須 string；enum 型別須與 type 一致；rate 1000–1,000,000、channels 1–64；
   `sample_rate` 與 `rate` 同時宣告 enum 時必須相同）。舊 manifest 沒有 `output` 即完全跳過。
2. **回覆契約（既有行為，現在真的被 shipped plugin 使用）**：manifest 有 `output` 時，
   `plugin_registry.run`（capability dispatch 的入口）以 `_matches_output` 驗證 adapter 回覆的
   required／properties／enum；違反即 `protocol_error`，dispatch 不重試同一 adapter。
3. **生成檔案契約（gate）**：`production/output_sanity.evaluate_voice_prep` 在 manifest 宣告
   `output` 時，除 required 外追加拿：
   - 宣告的 `sample_rate`／`rate` enum 必須同時包含回覆值與 WAV header rate；
   - 宣告的 `channels` enum 必須包含 WAV header 聲道數；
   - 宣告的 `format` enum 必須包含實際容器（gate 可量測的 WAV）；
   - 違反 → hard `AUDIO_REPLY_CONTRACT_VIOLATION`（`failure_reason=AUDIO_RATE_CONTRACT`）；
     required 缺欄位 → hard `AUDIO_REPLY_CONTRACT_MISSING`；證據新增 additive
     `manifest.declared`。
   - 沒有 `output` → 既有 advisory `AUDIO_MANIFEST_CONTRACT_ABSENT` 與其餘輸出完全不變。
4. **voice.voxcpm2 1.1.1 staging manifest** 宣告 48000 Hz、單聲道、WAV、必要回覆欄位
   （required `ok,wav,sample_rate,samples,sha256`）；隔離 registry 安裝後 gate 讀到並強制。
   fixture mismatch（44100 Hz 對 declared 48000）→ fail closed。
5. **加性證明**：以 baseline `7ba9bef` 擷取的 committed golden（contract-absent gate 結果，
   去除時間戳與 fixture 路徑後逐位元）在本切片程式下完全相等。

## 2. 契約形狀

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

- 仍是 `ls5-plugin/1`，沒有 schema 版本 bump；`output` 不存在時，manifest 驗證、
  registry.run 與 gate 行為都與舊版相同。
- `type`／`required`／`properties`／`items`／`enum` 是既有 JSON-Schema 子集；媒體欄位語意
  由本切片在安裝時補驗（見 §3）。
- required 的欄位必須出現在 adapter 回覆中；`channels`／`format` 不要求出現在回覆裡，
  gate 以生成檔案的實際 header／容器比對。
- 只有 enum 是可強制的宣告；只寫 `{"type":"integer"}` 的 sample_rate 不會被 gate 當成值契約
  （但仍然驗型別，安裝期不會被誤用成字串）。

## 3. 驗證點與硬失敗（實作位置）

| 時機 | 實作 | 行為 |
|---|---|---|
| install／update／index／url | `plugin_registry.validate_manifest` → `_validate_output_schema` → `_validate_media_output` | 非法 schema／型別／enum／範圍／rate 不一致 → `PluginError`，不安裝 |
| capability dispatch（`plugin_dispatch`） | `plugin_registry.run` 的 `_matches_output` | adapter 回覆違反 required／type／enum → `protocol_error`，dispatch 記錄後不重試 |
| new-work AUDIO_PREP gate | `output_sanity.evaluate_voice_prep` 的 `_check_manifest_contract` | 回覆或 WAV header 的 rate／channels／format 與宣告不符 → hard finding → `AutoStageError`（`F-AUDIO-CONTRACT`），無 timeline／master |
| 沒有 `output` | 同一函式提前 return | 既有 advisory、既有 findings/records/ratios 完全不變（golden 比對） |

證據 additive：gate 結果的 `manifest` 區塊在契約存在時多 `declared`
（`sample_rate/rate/channels/format` 的 enum 清單）；不存在時仍是
`{output_contract: absent, required: []}`，與 baseline 相同。

## 4. 變更（commit `d44a8b0`）

- `production/plugin_registry.py`（+77）：`OUTPUT_MEDIA_FIELDS`／`OUTPUT_RATE_RANGE`／
  `OUTPUT_CHANNELS_RANGE`、`_validate_media_output`；`rollback` 還原目標版本 manifest
  （回滾後 `installed_manifest` 與 current 版本一致；資料包 `resolve_content` 不再誤 fail closed）。
- `production/output_sanity.py`（+95/−31）：`_declared_enum`／`_contract_view`；
  `_check_manifest_contract` 改收 WAV header，強制 rate／channels／format；結果新增
  `manifest.declared`（僅契約存在時）。
- `tools/new_work_production.py`（+7/−2）：gate 重建回覆帶 `wav`（required 可涵蓋檔案路徑）；
  `_fallback_forbidden` 的 callback 同時接受 stage（job,data_dir）與 capability（無參數）呼叫，
  避免回覆違反契約時被誤報成 timeout。
- `plugins-work/voice-voxcpm2-v1.1.1/manifest.json`（+50）：新增上述 `output` 宣告與 i18n 說明
  （staging source；已安裝的正式 1.1.1 維持舊 manifest，本切片不改正式資料）。
- 測試：`tests/test_manifest_output_contract.py`（新）、`tests/test_new_work_production.py`（+3
  pipeline 契約案與 helper 擴充）、`tests/test_plugin_registry.py`（rollback manifest 斷言）、
  `tests/test_plugin_authoring_packs.py`（模型設定插件含 output 契約）。
- golden：`tests/fixtures/output-sanity-absent-baseline.json`（114 行；baseline `7ba9bef` 擷取，
  head 欄位即 baseline；sha256 `186909f5…`）。

## 5. 加性證明（contract absent 逐位元）

方法：`<local-workspace>/plugin-authoring/gate_absent_baseline.py` 在改動前的 baseline 用固定 fixture
（48000 Hz、1760 ms、10 字、ASR transcriber 回原文、plan 2000 ms）呼叫
`evaluate_voice_prep(voice_manifest={})` 與 `voice_manifest=None`，凍結 `_now` 後把
`generated_at` 固定、fixture 路徑正規化為 `<fixture>`，寫入 golden；並斷言
`{}` 與 `None` 兩種無契約呼叫結果相同。改動後同一 fixture 再跑，結果與 golden 完全相等
（測試 `test_contract_absent_gate_result_is_identical_to_the_baseline_golden`；證據 summary
`absent_matches_baseline_golden=true`）。

## 6. 隔離 registry 實測（voice 1.1.1 staging manifest）

在 `<local-workspace>\plugin-authoring\registries\task3\plugins\`（`<data-dir>/plugins` 複本）
用既有 `plugin_registry.install` 安裝更新後的 staging manifest；正式資料零寫入。實測：

| 情境 | 結果 |
|---|---|
| 安裝 staging voice 1.1.1（有 output） | receipt `{plugin: voice.voxcpm2, version: 1.1.1, previous: 1.1.0, enabled: true}`；`installed_manifest.output` 存在：required 5 欄、sample_rate／rate enum `[48000]`、channels `[1]`、format `["wav"]` |
| 44100 Hz fixture 對 declared 48000 | **hard fail**：`AUDIO_REPLY_CONTRACT_VIOLATION`（fields `sample_rate`／`rate`／`header.sample_rate`），reason `AUDIO_RATE_CONTRACT` |
| 48000 Hz fixture | pass；`manifest.declared={sample_rate:[48000], rate:[48000], channels:[1], format:["wav"]}` |
| channels 宣告 `[2]` 對單聲道 WAV | **hard fail**：`AUDIO_REPLY_CONTRACT_VIOLATION`、field `header.channels` |
| 安裝前舊正式 manifest（無 output） | gate pass＋advisory `AUDIO_MANIFEST_CONTRACT_ABSENT`（舊行為） |
| absent golden | 與 baseline 逐位元相同 |

## 7. 測試

| 集合 | 結果 |
|---|---|
| `tests/test_manifest_output_contract.py`（12 案：staging manifest 宣告／舊 manifest 仍 valid／4 個非法媒體宣告／generic reply schema／install 讀回＋44100 mismatch／48000 pass／channels+format／required／absent golden） | **12 passed** |
| `tests/test_new_work_production.py` 新增 3 案：installed manifest 契約到達 gate（48k fake voice）、檔案違反 channels 契約 fail closed（無 timeline）、回覆違反 required 的明確拒絕（fallback 不再 masked timeout） | **37 passed**（全檔） |
| `tests/test_output_sanity_gate.py`（既有 25＋案，含 S1 的 manifest required／enum 案） | pass |
| 插件／能力／內容包／creative 回歸 24 檔 | **300 passed** |
| new-work／gate／voice 回歸 5 檔 | **103 passed** |
| `ruff check`（4 程式檔＋3 測試檔） | All checks passed |

## 8. 殘留

1. `voice.voxcpm2` **正式 installed 1.1.1 仍是舊 manifest（無 output）**：本切片只更新 staging
   source（`plugins-work/voice-voxcpm2-v1.1.1`），依邊界不改 `<data-dir>`。正式啟用需把 staging
   重新安裝到正式 registry（屬正式資料變更），之後 gate 才會在正式 run 記
   `manifest.output_contract=present`；在那之前正式 run 維持 advisory absent，行為與舊版相同。
2. gate 只量測 WAV；非 WAV 容器的 `format` 宣告目前無法被強制（會以實際 WAV 判定）。
3. channels／format 宣告目前不要求出現在 adapter 回覆（以檔案為準）；若未來希望回覆也宣告，
   可加 required，但會需要 adapter 改版。
4. S1 文件 `RESULT-voice-sanity-gate.md` §7.2 的 follow-up（在 installed manifest 加 output）
   在 staging 層完成；正式 registry 的對應重裝仍待整合者。
5. 無 release build／publish；無新依賴；delivery verdict／QC 未改。
