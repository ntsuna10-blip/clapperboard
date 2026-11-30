# FINAL AUTONOMOUS PRODUCTION CONVERGENCE（整併版）

來源：2026-11-30 使用者工作單 01–13。整併至現役唯一目標／任務清冊，不建立平行目標。

## 與現況校正
- 工作單稱現行公開版本 v2.1.7；實際已發布 **v2.1.8**（`2.1.8-release-20261201o`，sha256 3467ad76…，MAXIMUM CORE INTELLIGENCE 首批）。保留 v2.1.8，不降版、不重發 v2.1.7。
- 正式製片付費 API 暫停：openai key invalid/max_cost=0、無 gemini；不測試金鑰/額度，不做扣費；路由/攔截以現有測試驗證。
- 已具備：唯一核心、插件契約/登錄/隔離/插件中心、能力目錄/發現/效益、output sanity/ASR gate、scheduled audio contract、交付 verdict、排程/migration/recovery、voice 1.1.1 48k、music bed、valid master b03b6f51、v2.1.8 100/100 dev-env 驗收。
- 真實缺口：本地創作模型/API 授權（無有效本地文字創作 runtime 已驗證）；純創意插件免程式碼/model-config 實例；adaptive 校正改善/回退量化；fresh interrupted production+local repair 端到端；manifest `output` 契約；部分 20 gaps（遠端扣款、CJK/長路徑回歸、多模態缺陷定位）。

## 執行優先與驗收分類（A–E）
A. 不依賴外部 API 的製片工程能力：核心/插件/確定性/排程/驗收/修復/硬體自適應。
B. 本地模型真實自主創作能力：需實際本地創作模型；不得由開發代理代寫或固定模板冒充。
C. 核心自主發掘/組合/控制/校正插件：P1/P2/P3/P4/P5 已落地，需更多真實作者/用途實例。
D. 無人值守自主產片：排程+Studio 關閉+新作+中斷續接+母帶；創作模型未解前只能以已授權 story spec 驗證工程，不宣稱自主創作。
E. 雲端 API：依指示暫緩，保留接口/成本控制，不驗額度/金鑰。

## 停止條件
所有非 API 必要工程能力完成且唯一剩餘阻擋為本地創作模型/API 授權時，停止非必要開發，留下阻塞收據，不增加功能延長開發；無重大缺陷後進入「the series」自主製片（不得以假成果掩蓋阻塞）。