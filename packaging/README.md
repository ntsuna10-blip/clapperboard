# Windows 安裝包

`Clapperboard-<版本>-Setup.exe` 由 [Inno Setup 6](https://jrsoftware.org/isinfo.php) 以 `clapperboard.iss` 建置。

1. 以 wheel 內的 `clapperboard/`、官方 Python 3.12.8 embeddable（`python/`）、`config/tools.json`（`python` 設為 `python/python.exe`）、空白 `knowledge/INDEX.md`、授權文件及本目錄的 `clapperboard.cmd`、`shell.cmd`、`clapperboard ffmpeg install（安裝程式與 Studio 共用）` 組成 `stage/`。
   在 `packaging/` 執行下列指令，把已鎖定 SHA-256 的 NumPy 與 Pillow wheels 安裝到 staging。保留 `.dist-info` 與其授權文件，供安裝包一併交付。

   ```powershell
   uv pip install --requirements analysis-wheels.txt --require-hashes --only-binary :all: --no-deps --python-version 3.12 --python-platform x86_64-pc-windows-msvc --target stage/python/analysis
   [IO.File]::WriteAllLines((Resolve-Path stage/python/python312._pth), @('python312.zip', '.', '..', 'analysis'), [Text.UTF8Encoding]::new($false))
   stage/python/python.exe -B -c "from clapperboard.diagnose import probe_image_analysis; assert probe_image_analysis()['available']"
   ```
2. 將 Inno Setup 非官方語言檔 `ChineseTraditional.isl` 放在 `clapperboard.iss` 旁，執行 `ISCC.exe clapperboard.iss`。

安裝為使用者層級（不需系統管理員）。FFmpeg 由使用者在安裝時自 BtbN/FFmpeg-Builds 下載，不隨安裝包散布。升級只替換 `clapperboard/` 與 `python/`；`runs/`、`models/`、`runtime/`、`config/tools.local.json` 及 `knowledge/` 不會被覆寫或解除安裝。安裝路徑請保持簡短，以免超過 Windows 260 字元路徑限制。
