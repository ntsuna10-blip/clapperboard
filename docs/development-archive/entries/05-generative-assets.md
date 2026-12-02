# 生成式素材編譯與再利用

| 欄位 | 內容 |
| --- | --- |
| 分類 | 歷史實測、選用（tested / opt_in） |
| 狀態 | 逐項見本文證據標記；分類範圍：分類僅指已有歷史測試的選用片段快取；通用素材編譯仍是研究 |
| 驗證日期 | 2026-11-30：引用原碼的基準日期，不代表本次實機驗收 |
| 編輯日期 | 2026-12-02 |
| 授權 | 專案 GPL-3.0-only；外部資料依原來源授權 |

## 問題

生成式素材編譯是把已取得的圖像、影片或聲音，整理成可引用、局部修改及重用的衍生資產。核心決策是先保留原始內容，再按需求抽取結構；光柵原圖本身也可以是正式素材，不必全部向量化。這是研究方向，不能由一份工具清單推定整套能力已部署。[1]

## 原則

原始素材、衍生結構、實際修改與採納各自保留來源。只有能改善具體修改的結構才值得建立，不以格式轉換數量衡量能力。

## 試過與失敗

同一雜湊不能證明授權仍有效；分割成功不能證明透明邊緣正確，模型支援某格式也不能證明下游已消費。已有片段快取不代表各種生成素材已通用編譯。

## 決策

**RESEARCH｜依修改需求選擇最少結構。** 改招牌文字可用獨立文字層，改色可用遮罩，有限視差可用深度與分層；新視角或既有結構無法表達的表演則仍需要生成。結構化的價值是讓有效修改更可控，而非限制創作都變成固定模板。

| 衍生型別 | 合理用途 | 不可外推的能力 |
| --- | --- | --- |
| SVG／獨立文字層 | 平面幾何、改字、改色 | 路徑存在不代表語意可控 |
| RGBA／遮罩 | 分層合成、去背、局部修改 | 分割遮罩不等於精確透明度 |
| 軌跡／姿態／深度 | 附著點、有限動作或視差 | 追蹤點不等於骨架；相對深度不等於物理距離 |
| 骨架／場景／材質 | 已有資產的可控重播 | 無法恢復原圖從未顯示的幾何或內容 |

這些是表示法及適用邊界，不是已完成的功能表。遮擋處補全應保留「推估或生成」來源；透明邊緣、座標、色彩與圖層順序都需在實際重合成中核對。[1]

**IMPLEMENTED｜已有可復用的版本及快取基礎。** 公開 `EpisodeAssets` 在其既有素材範圍內保存來源、修訂及內容，重送不一致請求回報衝突；產物圍籬保護已鎖定成果。`SegmentCache` 以來源、片段、輸出尺寸／幀率及編碼器身分建立內容鍵，命中時重驗大小與雜湊。這支持特定素材與正規化片段重用，不等於通用 SVG、骨架或分層編譯器已完成。[2][3]

**RESEARCH｜內容定址與修訂控制各有責任。** 內容鍵回答「是否為同一份內容及計算條件」，版本比對回答「是否仍可採納到目前修訂」。快取命中仍須符合授權、用途與採納範圍。局部改色不應迫使無關語音或鏡頭重生；模型升版也不會自行改變已採納原圖的歷史事實。[1][3]

**PARTIAL｜跨階段引用必須查到真正的消費者。** 公開預設插件宣告的關鍵影格種類，與部分 adapter 實際回傳的片段種類仍有落差；另有 Comfy 路徑會讀取首幀圖片。應依路徑核對實際輸入，而非因兩個階段都成功就宣稱它們共用了同一採納資產。[4]

**RESEARCH｜保留衍生型別與修改範圍。** 深度、法線、運動向量、遮罩與色彩通道各有語意，多層或多部分檔案須核對實際保留的名稱、數量與中繼資料，不能全部當 RGB 調色。局部修補保留原圖、遮罩及修補版本，檢查遮罩外像素、接縫與跨幀連續；整張重生不等於局部修復。共用骨架、動作或場景更新前先辨認引用者，單鏡覆寫不直接改掉共享原件。可編輯介面也不授予素材權利或任意檔案寫入權。

## 目前狀態

**RESEARCH**：優先沿用現有 CPU 幾何、圖層合成、文字與媒體工具，只有具體缺口才評估分割、向量或生成模型。新格式需驗證安全解析、完整重合成、修改範圍、來源可追溯及正式採納；效果比較應計入首次結構化、修正、重試與人工時間，不能預填節省率。

**UNKNOWN**：目前沒有足夠公開證據支持通用素材編譯已在正式作品持續降低成本。ComfyUI、Blender 保留正式支援方向且由使用者選配；基準清冊仍有舊退役限制，這是政策與公開碼的落差，不代表本次文件已修復。真正退役的資產或撤回授權仍不得經快取復活。[6]

## 授權與來源

程式授權與第三方界線依 [LICENSE](../../../LICENSE)、[第三方告知](../../../THIRD_PARTY_NOTICES.md)。引用規格或上游能力不表示已整合，也不授予模型權重、角色、聲音或素材使用權。

## 證據

公開原碼基準：`8ebd732b128f07b3b804e2ef8eb66c73199ebc8d`。以下是可核對的實作位置，行為主張以此版本為限。

片段組裝測試包含冷、暖快取及損壞片段只重編的案例；素材測試涵蓋保存與修訂衝突。這些公開測試可說明既有契約，本文未重新執行，也不將其升格為所有資產型別的 **VERIFIED** 驗收。[5]

- [`episode_assets.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/episode_assets.py)
- [`production/segment_cache.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/segment_cache.py)
- [`production/assemble_story_cut.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/assemble_story_cut.py)
- [`tests/test_story_cut_assembly.py`](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_story_cut_assembly.py)

1. 表示法參照：[SVG 座標規格](https://www.w3.org/TR/SVG2/coords.html)、[OpenTimelineIO](https://opentimelineio.readthedocs.io/en/latest/)、[W3C PROV 資料模型](https://www.w3.org/TR/prov-dm/)；僅作設計來源，不構成拍板整合證據。
2. [既有素材保存與修訂](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/episode_assets.py)
3. [內容定址片段快取](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/segment_cache.py)、[產物控制](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/auto_producer.py)
4. [NPR 輸出](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/plugins/npr.illustration/1.2.0/adapter.py)、[Comfy 片段輸入](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/comfy_local_exec.py)
5. [組裝與快取測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_story_cut_assembly.py)、[素材測試](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/tests/test_episode_assets.py)
6. [基準能力清冊](https://github.com/ntsuna10-blip/clapperboard/blob/8ebd732b128f07b3b804e2ef8eb66c73199ebc8d/production/capability_catalog.py)

## 相關

[研究總覽](../README.md) · [品質與可靠性](07-quality-and-reliability.md) · [歷史決策](09-superseded-decisions.md)

## English summary

Preserve accepted source bytes and derive only the structure a useful edit requires. Existing asset revisions and segment caching provide reusable foundations, while broad vector, layer, rig and depth compilation remains research. Cache identity, current authorization and adoption are separate checks. Savings and cross-stage reuse require evidence from the actual consumer and accepted production output.
