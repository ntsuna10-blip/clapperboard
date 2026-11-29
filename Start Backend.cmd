@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run Setup-LS5.ps1 before starting the LS5 backend.
    exit /b 1
)
if not defined LS5_DATA_DIR set "LS5_DATA_DIR=%~dp0data\trial-data"
".venv\Scripts\python.exe" -X utf8 -B -m studio --data-dir "%LS5_DATA_DIR%" %*
exit /b %errorlevel%
