@echo off
rem Studio-free scheduled production wrapper (packaged entry).
rem Contract: run from the installed app tree, use the bundled runtime, keep UTF-8,
rem forward CLI arguments, and propagate the exact exit code. ASCII-only file.
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "APP_ROOT=%CD%"
set "INSTALL_ROOT=%APP_ROOT%\..\..\.."
set "PYTHON=%LS5_PYTHON%"
if not defined PYTHON set "PYTHON=%INSTALL_ROOT%\runtime\python\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
if not defined LS5_SCHEDULED_DATA_DIR set "LS5_SCHEDULED_DATA_DIR=%INSTALL_ROOT%\data"
if not defined LS5_SCHEDULED_OUT_ROOT set "LS5_SCHEDULED_OUT_ROOT=%INSTALL_ROOT%\data\scheduled-production"
if not "%~1"=="" goto :custom
"%PYTHON%" -X utf8 -B tools\scheduled_production.py --data-dir "%LS5_SCHEDULED_DATA_DIR%" --new-work-provider local-llama-cpp --shots 3 --out-root "%LS5_SCHEDULED_OUT_ROOT%"
goto :done
:custom
"%PYTHON%" -X utf8 -B tools\scheduled_production.py %*
:done
exit /b %ERRORLEVEL%
