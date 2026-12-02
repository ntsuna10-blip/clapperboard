# 代理接續與推理治理

| 欄位 | 內容 |
| --- | --- |
| 分類 | 研究（research / isolated） |
| 狀態 | 逐項見本文證據標記；分類範圍：跨代理設定、接續與成本證據的整併研究 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

代理程式可啟動、服務有憑證或 MCP 列出工具，只能說明某一入口存在。真正的接續需要把使用者意圖、實際設定、既有成果、尚未結清的外部工作及授權範圍一併保留。原生代理能力應透過現有核心整合。

## 原則

固定計算、預算、狀態及已知規則由確定性程序處理；只在可檢驗的推理或上下文不足時考慮提升推理強度。使用者鎖定與費用授權優先，跨代理移交傳遞結論和證據索引。

## 試過與失敗

歷史多代理研究以隔離呼叫觀察到：請求中的有效參數不一定都出現在事後雜湊，執行中設定也可能污染收據；另有外部工作未知時進入核心回退的條件反例。這些不是四個原生代理在正式環境的完整比較，也不能推論所有入口都缺少上游防護。

## 決策

**IMPLEMENTED／PARTIAL｜先使用原生入口與既有橋接。** 公開樹已有 MCP 工具、導演橋接、Yoko 工作與 mailbox。各路徑的作業身分、支援操作及資料所有者不同；相同 UUID 格式不代表同一作業領域。查詢錯誤領域得到未知，不應促使系統重建工作。這些局部實作不等於所有代理已完成正式端到端接線。

**RESEARCH｜要求、解析與觀察分開。** `Requested` 保存要求；`Resolved` 保存依版本、政策與能力解析後的凍結設定；`Observed` 保存可見的請求或供應商回執及其證據種類。同一快照應用於派送與摘要，不反轉合併順序以繞過鎖定。無法觀察的模型內部推理強度維持未知，普通 JSON 紀錄也不稱為密碼學證明。

單次覆寫保持任務作用域，不以暫改共用設定再還原實現。會沿 Session 保留的設定需隔離或每輪完整解析，接續使用明確識別，不退回最近會話。唯讀角色文字與 Git worktree 也不能代替實際工具權限及共享資料的寫入邊界。

**RESEARCH｜接續保留原操作的責任。** 原生 Session 參照需要 provider、執行介面、版本、帳號及 workspace 作用域；作用域不合時由核心有效產物接續。同一操作的 attempt、子任務、代理切換與外部未知費用不能清零。新作品或明確重新生成可建立新操作，不能把相同提示詞摘要設成全域唯一限制。

**RESEARCH｜持久化、checkpoint 與自動啟動各有責任。** 已研究的 DSH 固定版本把儲存 backend、語意 checkpoint 與 Goal activation 分開；恢復的 Goal 可以仍是 active 但未啟動接續。記錄工具已派送也不能證明外部副作用完成。應核對現役原生組態，讓既有製片宿主持有作品執行生命週期，不能承諾 Session 存在就必然在重啟後自動產片。[1]

上下文預檢須依實際序列化請求核對 token、訊息數、位元組與工具等適用限制。更換主模型後，摘要路由仍可能失效；提高推理強度並不修復摘要或查詢邊界。這些屬接續設計條件，未宣稱現役已發生相同事故。

**RESEARCH｜記憶與查詢不產生新授權。** 召回過往限制、模型遵守限制與工具實際限制存取是不同關卡。查詢 filter 不等於 caller authorization；暫存或 spill 引用也不適合作為唯一正式證據副本。共用搜尋可保留衍生索引，正式作品與收據維持原有 owner。

空集合、有限作用域與全域存取須有不同語意，空值不可變成不設限；查無結果也可能是語系、分詞或短查詢漏檢。外部卡片、檢索結果及記憶均不自行授予工具、費用或檔案權限，一次修正不自動變成永久偏好。精簡工具輸出仍保留錯誤、退出狀態、雜湊、收據及可取回原文。

**PARTIAL｜預算與停止已有基礎，不能擴大保證。** 現有路由與預留帳本應復用，但供應商最終帳單、已開始的外部工作及跨嘗試總額仍須對帳。本機停止新派送不等於供應商費用硬上限。停止已受理、程序已停止、外部結果確定與成果可採納要分開；晚到成功可登記實際費用，不能復活取消工作。

**RESEARCH｜改善依根因與有效成果衡量。** 缺檔、權限、記憶體不足、限流或路由錯誤先修本因；有界升級、獨立候選與模型推薦僅用於剩餘的推理需求。比較相同要求下的被採納成果、完整費用與人工時間；不能以高 effort、更多代理或回答較長當成改善。

## 目前狀態

**UNKNOWN**：目前沒有足夠可公開證據支持四代理在同條件下的優劣、節省率或現役接續全覆蓋。特定模型參數須依當前 provider 與執行介面核對，本文不凍結易過期的模型排行榜或未驗參數。既有功能旗標與額度政策不因研究文件而變更。

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

公開碼支持上述局部 owner 與資料流映射；歷史隔離測試只支持各自反例。本次沒有登入原生代理、操作私人 Session、提交付費推論或測試正式交付。

- [`server.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/server.py)
- [`production/director_bridge.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/director_bridge.py)
- [`production/yoko_story.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/yoko_story.py)
- [`production/yoko_mailbox.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/yoko_mailbox.py)
- [`production/adaptive_router.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/adaptive_router.py)
- [`production/skill_rules.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/skill_rules.py)
- [`production/auto_producer.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
- [`tests/test_yoko_mailbox.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_yoko_mailbox.py)
- [`tests/test_shot_mcp.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_shot_mcp.py)

- [MCP 工具契約](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)
- [W3C 來源資料模型](https://www.w3.org/TR/prov-dm/)

1. DSH 原始來源，僅對引用版本成立：[checkpoint policy](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/session/session-checkpoint-policy/README.md)、[Goal 生命週期](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/goal/goal/README.md)。這些上游能力不是拍板現役已掛載的證明。

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Use native agent entry points and existing bridges while preserving operation scope, authorization and unsettled effects. Requested settings, resolved settings and observable execution evidence have different meanings. Cross-agent continuation, total cost and reasoning benefits require scoped production evidence; broad comparative claims remain unknown.
