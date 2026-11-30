# content.night-market 1.0.0（純資料創作包）

夜市霓虹雨棚的導演風格檔，用來示範「新增相容能力只需插件資料，不用改核心」：
manifest 只宣告既有 `content.style-profiles` capability 與 `data.assets`（role
`style_profile`、schema `ls5-style-profile/1`、宣告 sha256），沒有 `entry`、
`permissions.exec=false`，核心只讀 JSON、不執行任何插件碼。

- 安裝（既有 plugin 中心／registry API）：

      python -m production.plugin_registry --data-dir <isolated-data> install --source plugins-work/content-night-market-v1.0

- 生效：由 `tools/new_work_production.stage_story` 在故事 spec 沒有 style 時，以
  capability `content.style-profiles`、role `style_profile` 解析；明確的
  使用者／故事 style 永遠優先且不讀本包。
- 選路：與其他資料包同用 registry 契約（鎖定 → priority → plugin id）。要讓本包在
  驗收中勝出，可用既有控制 API 設 priority（例如 10）：

      python -m production.plugin_registry --data-dir <isolated-data> control voice...  # 見 development/PLUGIN-AUTHORING-ACCEPTANCE.md

- 內容變更需同步 manifest `data.assets[0].sha256`；不符時 `load_pack`／
  `resolve_content` fail closed。
