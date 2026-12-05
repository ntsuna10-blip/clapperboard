# Windows 安裝包

`Clapperboard-<版本>-Setup.exe` 由 [Inno Setup 6](https://jrsoftware.org/isinfo.php) 以 `clapperboard.iss` 建置。

1. 以 wheel 內的 `clapperboard/`、官方 Python 3.12.8 embeddable（`python/`，`python312._pth` 內容為 `python312.zip`、`.`、`..`）、`config/tools.json`（`python` 設為 `python/python.exe`）、空白 `knowledge/INDEX.md`、授權文件及本目錄的 `clapperboard.cmd`、`shell.cmd`、`tools/get-ffmpeg.ps1` 組成 `stage/`。
2. 將 Inno Setup 非官方語言檔 `ChineseTraditional.isl` 放在 `clapperboard.iss` 旁，執行 `ISCC.exe clapperboard.iss`。

安裝為使用者層級（不需系統管理員）。FFmpeg 由使用者在安裝時自 BtbN/FFmpeg-Builds 下載，不隨安裝包散布。升級只替換 `clapperboard/` 與 `python/`；`runs/`、`models/`、`runtime/`、`config/tools.local.json` 及 `knowledge/` 不會被覆寫或解除安裝。安裝路徑請保持簡短，以免超過 Windows 260 字元路徑限制。
