# 研究與設計來源查核

以本機 `main` 的 `e8d84bec50e17a8dc8706ecc7ac5421b9fe1f616` 為基準，另查同一專案內的原檔快取、收據與本機 Git 歷史。上游授權表述以已保存的證據為限。GitHub 與 LS5 工作區均未連線或開啟。R 系列僅以輪次 ID 引用。

收斂矩陣、Mosael、LS5 規則及藝術／受眾研究列為 **inspiration**。PicoTrex 與 ZeroLu 的提示詞快取列為 **external**。來源授權與既有署名記錄隨授權文件保留。

## 16 個收斂來源與原生實作

[收斂矩陣](../runs/convergence/matrix.json#L3) 已納入版本控制，基準是 `99e8db52469e50e0aff2499162f72ad4d146caa4`。矩陣列出 3 項採用、2 項選配、11 項淘汰。下表中專案帳號是矩陣記載的來源署名。授權取自矩陣所記載的上游條款；各固定樹連結及檔案證據均保存在矩陣，這次未查遠端。採用狀態描述對拍板的設計取捨，個別外部素材的來源、授權與署名依其自己的條件。

| 來源 | 固定 revision | 本機記載的條款及使用範圍 |
| --- | --- | --- |
| [heygen-com/hyperframes](https://github.com/heygen-com/hyperframes/tree/49b1df378a268fd2187d4c5513a8406db31e1cf1) | `49b1df378a268fd2187d4c5513a8406db31e1cf1` | Apache-2.0 程式。登錄庫素材、GSAP、字型、權重各有條件。採逐幀取樣與預覽／輸出對齊概念，拍板使用既有 FFmpeg 合成。 |
| [nexu-io/html-video](https://github.com/nexu-io/html-video/tree/ae9a8cd3a7ec07daaf36d91e5f8ae020f971b631) | `ae9a8cd3a7ec07daaf36d91e5f8ae020f971b631` | Apache-2.0。選配 Remotion 有獨立條件，模板與音訊須逐件核對。僅比較。 |
| [motion-canvas/motion-canvas](https://github.com/motion-canvas/motion-canvas/tree/7b91435c301d530351dcf5ebb91dd139c002e405) | `7b91435c301d530351dcf5ebb91dd139c002e405` | MIT 核心，FFmpeg exporter GPLv3，品牌與示範媒體權利待核。僅比較。 |
| [midrender/revideo](https://github.com/midrender/revideo/tree/b5de67a009a55aa2768a1e178b0446b2479a0b4e) | `b5de67a009a55aa2768a1e178b0446b2479a0b4e` | MIT 核心與 renderer，示例子模組及品牌媒體待核。僅比較。 |
| [ManimCommunity/manim](https://github.com/ManimCommunity/manim/tree/637c86fd63af247eee6adde55fb9280a8e2ac422) | `637c86fd63af247eee6adde55fb9280a8e2ac422` | MIT（兩份授權文件），示例圖像及系統／TeX 字型另核。僅比較。 |
| [nexu-io/openmotion](https://github.com/nexu-io/openmotion/tree/c6e3feca2e6c2bd4a8f940d43b9792cc0c9eaa43) | `c6e3feca2e6c2bd4a8f940d43b9792cc0c9eaa43` | Apache-2.0 應用，素材混合 CC0、CC BY 4.0 及第三方條件，Guanmo 權利有限，OFL 字型。僅比較。 |
| [givemotion/givemotion](https://github.com/givemotion/givemotion/tree/49aed57f50b316b47fb5f641bcf0c6c22d6cf04c) | `49aed57f50b316b47fb5f641bcf0c6c22d6cf04c` | MIT，七種 OFL 1.1 字型。僅比較。 |
| [dmtrKovalenko/fframes](https://github.com/dmtrKovalenko/fframes/tree/779928ac7f6deee550cf30a6865b689a0186ad08) | `779928ac7f6deee550cf30a6865b689a0186ad08` | MIT；第三方示例剪輯與音訊未見再散布授權，示範字型逐件待核。僅比較。 |
| [venthewise/frame-motion](https://github.com/venthewise/frame-motion/tree/0a9077dde9b525c2f5ce9ce1e8baff2380fa35db) | `0a9077dde9b525c2f5ce9ce1e8baff2380fa35db` | MIT，內有自身 HTML 示例。僅比較。 |
| [linebender/resvg](https://github.com/linebender/resvg/tree/bb15b793c181bcc723222d3cb59dd5d3c7e6ca82) | `bb15b793c181bcc723222d3cb59dd5d3c7e6ca82` | Apache-2.0 OR MIT，測試素材及字型逐件依原條款。比較後使用現有 FFmpeg 的 librsvg。 |
| [linebender/vello](https://github.com/linebender/vello/tree/01090deb078683c40126277c6ffb2f3d685f53ab) | `01090deb078683c40126277c6ffb2f3d685f53ab` | Apache-2.0 OR MIT，研究 shader 另有 Unlicense；Twemoji CC BY 4.0，字型逐件待核。僅比較。 |
| [lemomo-ai/lemo-opuscar](https://github.com/lemomo-ai/lemo-opuscar/tree/439b98af08b04400f8fd8a8dd19cd773c0c96532) | `439b98af08b04400f8fd8a8dd19cd773c0c96532` | 自有程式 MIT，文案提示 CC BY-NC 4.0 且有特定自製影片例外，示範 CC BY 4.0 範圍有限，字型 OFL。採聲畫、字幕與 QC 共用時間軸概念。 |
| [alchaincyf/huashu-art-motion](https://github.com/alchaincyf/huashu-art-motion/tree/c1ec25f0f632c0bb392e6f92c5a9b535c3b8ba40) | `c1ec25f0f632c0bb392e6f92c5a9b535c3b8ba40` | MIT，字型 OFL，展示角色及其他素材權利待核。鏡內運動區域熱圖列選配設計。 |
| [Vincentwei1021/video-shotcraft](https://github.com/Vincentwei1021/video-shotcraft/tree/c358f0c84e17d731fd4b16a96b4389675c8dc4bd) | `c358f0c84e17d731fd4b16a96b4389675c8dc4bd` | Apache-2.0，Remotion 4.0.484、Mixkit／Freesound 各有條件，舊音樂缺可追來源。收錄節拍相位與成片偏移設計。 |
| [openfilm/openfilm](https://github.com/openfilm/openfilm/tree/a097e440f3c1b34f89f63887a2bdb095526eca80) | `a097e440f3c1b34f89f63887a2bdb095526eca80` | MIT，自有 stock CC0，社群、語音、OFL 字型和模型各按原條款；轉換權重待核。版本／幀區間／區域覆審列選配設計。 |
| [OpenMontageInc/OpenMontage](https://github.com/OpenMontageInc/OpenMontage/tree/ba0f204eabf9e9e7ecbc7ad2f14a0c4988e39745) | `ba0f204eabf9e9e7ecbc7ad2f14a0c4988e39745` | AGPL-3.0，CMU 衍生動作、外部影片、OFL 字型及權重逐件依條款。收錄引擎與單片設計分開的原則。 |

- 本機提交 `2e887703b5f4f8e3c97f6006cc04180169523c49` 接入原生動態圖版。矩陣記明實作沒有匯入上游程式、媒體、字型或權重。實作使用作品指定的 PNG、SHA-256 和權利欄位，以及整數幀區間和淡變。驗證收據將燈籠圖版記為原創，技術 QC 為通過，使用者驗收為待定。這支持把 HyperFrames 放在設計致謝，外部執行工具 FFmpeg 另按實際使用列載。 [動態圖版程式](../clapperboard/motion_graphics.py#L10) · [電影工具索引](../knowledge/INDEX.md#L25) · 燈籠驗證（本機 `runs/convergence/lantern-v2/validation.json` 第 18 行）
- 在本機 `main` 查無 `f7d17bb9d9445c98894b424f707f14aa088ad80b` 熱圖及 `9129cb2960a59355b789b94b95840c2a3af385b9` 區域註記兩個提交的祖先關係。節拍相位可表述為已記入研究與導演原則，現有證據未建立獨立的節拍偏移功能已合併。矩陣未進行上游實測。 [收斂矩陣](../runs/convergence/matrix.json#L12) · [導演應用原則](../knowledge/INDEX.md#L25)
- Mosael 的本機唯讀副本與索引核對為 `v2.10.1`／`81431d9feac2287854206c6f535aacacab289a27`。Kinda Hall（Alndaly）的專有授權限定評估、學習及個人非商業用途，商業使用和原始碼或建置物再散布須先獲書面許可。拍板索引寫明只參考概念，獨立實作，未見其成為執行依賴。保留設計致謝即可表述目前有證據的使用。 本機授權（本機 `.refs/Mosael/LICENSE` 第 7 行） · [知識索引](../knowledge/INDEX.md#L67)

## R01–R60、品質研究與藝術方法

- R01–R60。Git 提交 `90e58d334329471c2010cf7c08eef872fdf43369` 記為使用者提供，原檔自述由 ChatGPT 完成桌面研究。主工作樹報告的 SHA-256 `0e0849f8bef3fb1e15c4409f0cadaf656edf9fc0f04f67b3e61ee4f511eba630` 與知識索引一致。JSONL 實數 60 個不重複輪次，各筆來源權利欄記「使用者提供研究」。這個欄位是來源標籤，未見公開再授權。致謝僅列 R-id。兩個受眾研究檔都已受 Git 追蹤，文件上的 ID-only 引用無法變更既有 repo 或歷史仍含原文的事實。 [受眾索引](../knowledge/INDEX.md#L54) · [研究報告](../CLAPPERBOARD_AUDIENCE_RESEARCH_60_ROUNDS.md#L9) · [結構化紀錄](../knowledge/research/audience/records.jsonl)
- `8df7148` 加入逐輪索引與選配受眾簡報。查詢程式會取回索引文字，再按報告 SHA 標示 `VERIFIED` 或 `UNVERIFIED`，該標示驗證來源一致性。發行或傳送權利需另據原始材料與交付範圍。 [查詢實作](../clapperboard/visual.py#L335)
- 品質／風格蒸餾文件與 JSON 在 `a637aa92fe90e865c27ee337c96e032f29cd76e5` 加入，亦記作使用者提供。舊研究包有 ID、版本與 SHA；所述 60 份參考檔為 58 份不重複內容，383 個索引來源參照與 192 筆主要知識不等於逐份全文審查。舊 JSON 的 `NOT_IMPORTED` 描述產製增量時的狀態，現行索引記載後續接入 33 項（13 項併既有受眾輪次、20 項新增操作索引），另 8 項保留為已有覆蓋、重疊或歷史。原私人素材、Library 識別及中繼資料的再散布權沒有在本機證據中確立。 [品質與風格研究](../CLAPPERBOARD_QUALITY_STYLE_DISTILLATION_2026-12-05.md#L5) · [現行索引](../knowledge/INDEX.md#L34)
- 已追蹤的藝術經驗索引有 7 筆條目、8 個 `local-use` 來源標記。Studio 設計方向與核驗經驗可依文件署名為指導或研究來源，該標記未提供公開授權。Studio CSS 指定本機字型 fallback。Studio 圖像另有本機生成提交 `210a007`，按資產及收據本身核對權利。 [藝術經驗](../knowledge/sources/art-lessons/curated.jsonl#L1) · Studio 設計方向（本機 `runs/studio-design/ART_DIRECTION.md` 第 11 行） · [Studio 字型](../clapperboard/studio.py#L734)

## PicoTrex、ZeroLu 與 LS5 沿革

| 來源 | 版本及本機權利證據 | 實際使用 |
| --- | --- | --- |
| [PicoTrex/Awesome-Nano-Banana-images](https://github.com/PicoTrex/Awesome-Nano-Banana-images/tree/2558bf0bb825be150c5d1aeab918cd90004882d3) | `2558bf0bb825be150c5d1aeab918cd90004882d3`，保存 Apache-2.0 授權。匯入原文 `README_en.md` 的 SHA-256 `899921e7c26f2147ce41bf5814aa75a729d28e7efbb6321b94cdfb7a40cec15d`。 | 140 個不重複提示詞 ID，記錄保留提示文字及來源。上游 README 包含第三方署名案例，逐則來源授權待核。 來源（本機 `knowledge/sources/picotrex-nano-banana/source.json`） · [保存的授權原文](picotrex-nano-banana-Apache-2.0.txt) |
| [ZeroLu/awesome-nanobanana-pro](https://github.com/ZeroLu/awesome-nanobanana-pro/tree/b00472563445368ea64ddba80a2e0cb65f8ffcd4) | `b00472563445368ea64ddba80a2e0cb65f8ffcd4`，保存 MIT 與 2025 ZeroLu 著作權聲明。匯入原文 `README.md` 的 SHA-256 `e8c31838aff9799cc04719aca31fc769eb18bab71bbe1c8f3557369317607a1a`。 | 69 個不重複提示詞 ID，記錄保留提示文字及來源。來源清單稱文字匯入，但 `raw/assets/` 實有 2 個 WebP 橫幅和 1 個 PNG 標誌。這三檔的權利待核。 來源（本機 `knowledge/sources/zerolu-nanobanana-pro/source.json`） · [保存的授權原文](zerolu-nanobanana-pro-MIT.txt) |

- 本機 `a67e302b8aad22f336083c3b30299c1408880bbf` 把 Markdown fenced blocks 匯入器、模型標籤查詢及當時的採用紀錄納入 Git。兩組資料目錄及快取均符合 `.gitignore`，在本機歷史的這兩個來源路徑下未見 Git 提交。匯入器保存來源原始 bytes、SHA、版本及授權。視覺索引可讀原始提示文字；`director_references()` 對外部提示輸出 ID 與受控技法詞。用在致謝時可表述為第三方提示參考，保留 Apache／MIT 責任範圍及另外的內容權利。若另行提供匯入內容，須逐件確認來源授權並隨附適用授權、版權聲明及適用的 Apache NOTICE／修改標記。 [忽略規則](../.gitignore#L11) · [匯入](../clapperboard/visual.py#L176) · [導演檢索](../clapperboard/visual.py#L314)
- LS5 是第一方前作／歷史來源。拍板 Git 的 `6b103669669fb12c40cb9fc4faa4ffe534e3e6df` 在 `check_model_source` 明記沿用 LS5 供應鏈守門規則。拍板本身實作模型檔標頭及發行者與衍生標記檢查。現有拍板端證據能支持歷史規則沿用，未建立 LS5 repo 的固定版本、是否有程式碼逐字搬移、該部分權利歸屬或 LS5 的一般再授權。可列為第一方沿革，無憑據的程式改作或權利判定留待確認。 [拍板守門程式](../clapperboard/visual.py#L776) · [專案規則](../AGENTS.md#L7)
- 本機另有可追溯的歷史物件來源。Basalt 執行檔的來源收據鎖定上游 `640211b1c008d2a745a0ba62aba7d2d900fcd646`，本機二進位與 CUDA 部件當初來自 LS5 的本機目錄，Basalt 與 CUDA 部件彼此依各自條款。產品計畫及 `c851afd` 記錄 Comfy 虛擬環境原先經 `ls5-torch.pth` 取用 242 個套件，後複製為獨立檔案，停用 `.pth` 並把舊連結移入隔離。既有靜態探針掃描 42,690 個候選檔案，Krea2 重播、Blender、Basalt、FFmpeg 探針皆記載沒有 LS5 執行路徑。知識索引仍有舊安裝參考。獨立性限測得的路徑及狀態，歷史複製時間和授權分別保留。 Basalt 來源（本機 `runtime/basalt-640211b/SOURCE.json` 第 1 行） · [產品計畫](../PRODUCT_PLAN.md#L18) · 靜態證據（本機 `runs/ls5-independence/static-probe.json` 第 1 行） · [舊安裝參考](../knowledge/INDEX.md#L109)

## BSAI 資產與世界評估

- [xm6018924／BSAI-ComfyUI-H3-Film-Factory](https://github.com/xm6018924/BSAI-ComfyUI-H3-Film-Factory/tree/a23c9e1352c224249bcebe9439d2184fd8df6742)（[MIT](https://github.com/xm6018924/BSAI-ComfyUI-H3-Film-Factory/blob/a23c9e1352c224249bcebe9439d2184fd8df6742/LICENSE)）。審查檔名與提示詞圖號的素材選取，以及參考圖面板偵測。拍板保留既有具版本雜湊與採納證據的劇場路徑。取用方式為比較研究。
- [xm6018924／BSAI_ComfyUI_Nodes](https://github.com/xm6018924/BSAI_ComfyUI_Nodes/tree/2760b32827b036d38157a34c1aa6d233797a835f)（README 宣告 Apache-2.0）。審查多參考 latent 與拼圖節點，維持 ComfyUI 原生 H3 介面。取用方式為比較研究。

## 持久劇場設計參考

以下皆列為 **inspiration**。拍板重用作品契約、版本化引用與製片收據來實作。上游套件、程式碼及模型分別由其權利人維護，本次發行樹只記錄來源。

| 來源與署名 | 上游程式授權或文獻 | 拍板採用的觀念 |
| --- | --- | --- |
| Bazel Skyframe，Bazel contributors | [Apache-2.0](https://github.com/bazelbuild/bazel) | 追蹤讀取依賴，反向傳遞影響。[文檔](https://bazel.build/reference/skyframe) |
| OpenTimelineIO，Academy Software Foundation 與貢獻者 | [Apache-2.0](https://github.com/AcademySoftwareFoundation/OpenTimelineIO) | 剪輯範圍與外部媒體引用概念。保留交換格式作為選項。[文檔](https://opentimelineio.readthedocs.io/en/latest/) |
| OpenUSD，Pixar 與貢獻者 | [上游 dev 授權](https://github.com/PixarAnimationStudios/OpenUSD/blob/dev/LICENSE.txt)，所查 OpenUSD 條文為 Tomorrow Open Source Technology License 1.0 | 場景階層與 layer。[詞彙](https://openusd.org/release/glossary.html) |
| Graphiti，Zep 與貢獻者 | [Apache-2.0](https://github.com/getzep/graphiti) | 時態與證據有效期。 |
| GraphRAG，Microsoft 與貢獻者 | [MIT](https://github.com/microsoft/graphrag) | 階層索引與查詢範圍。 |
| LightRAG，HKUDS 與貢獻者 | [MIT](https://github.com/HKUDS/LightRAG) | 分開查詢局部關聯與全域摘要。 |
| RAPTOR，Sarthi 等 | [論文](https://arxiv.org/abs/2401.18059) · [MIT 實作](https://github.com/parthsarthi03/raptor) | 從摘要選擇展開層級。 |
| Fast Downward，Helmert 等貢獻者 | [GPL-3.0-or-later](https://github.com/aibasel/downward#license) | 前置條件、動作與狀態轉移。 |
| TOON，Johann Schopplich 與貢獻者 | [MIT](https://github.com/toon-format/toon) | 共享欄位與值去重。 |
| LLMLingua，Microsoft 與論文作者 | [MIT 實作](https://github.com/microsoft/LLMLingua) · [論文索引](https://llmlingua.com/) | 以資訊保留度評估壓縮。拍板輸出維持 JSON 及精確控制值。 |
| blender-skills，© 2026 EL4CTEO | [MIT，9e2c3aa](https://github.com/EL4CTEO/blender-skills/blob/9e2c3aa216bafc7561287b1dcd3a40a09e69f508/LICENSE) · [固定版本說明](https://github.com/EL4CTEO/blender-skills/blob/9e2c3aa216bafc7561287b1dcd3a40a09e69f508/README.md) | **inspiration**。參考按需背景 Blender、UV/PBR、骨架及階段品檢。上游要求 Blender 5.2+，MCP 選配。未移植程式或安裝上游依賴。 |
| blender-skills，© 2026 blender-skills contributors（arjun988） | [MIT，904f095](https://github.com/arjun988/blender-skills/blob/904f095d8f36a6e72adaebb08d07f884a074743d/LICENSE) · [固定版本說明](https://github.com/arjun988/blender-skills/blob/904f095d8f36a6e72adaebb08d07f884a074743d/README.md) | **inspiration**。參考從 blockout 到正式資產的分段工作流。上游執行使用 BlenderMCP，拍板用既有背景 bpy。未移植程式或安裝上游依賴。 |
