@echo off
rem LS5 daily production wrapper for Windows Task Scheduler (prepared; not enabled here).
rem Contract: cd to the repository root, resolve the interpreter with the same convention
rem as Scheduled-Production.cmd, run the prepared daily runner against the local run root,
rem append stdout/stderr and the exact exit code to a small log, and propagate that exit
rem code. CREATIVE blocked => exit 2 with no story or master; nothing is generated or paid.
rem Overrides for verification: LS5_PYTHON, LS5_DAILY_RUN_ROOT, LS5_DAILY_PROVIDER_DB,
rem LS5_DAILY_LOG. This file stays ASCII-only so any console code page parses it.
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHON=%LS5_PYTHON%"
if not defined PYTHON set "PYTHON=python"
if not exist "%PYTHON%" set "PYTHON=python"
if not defined LS5_DAILY_RUN_ROOT set "LS5_DAILY_RUN_ROOT=<daily-run-dir>"
if not defined LS5_DAILY_LOG set "LS5_DAILY_LOG=<local-workspace>\logs\daily-production.log"
set "LOG_DIR=%~dp0"
for %%I in ("%LS5_DAILY_LOG%") do set "LOG_DIR=%%~dpI"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
set "RUN_OUT=%LS5_DAILY_LOG%.last-run.out"
echo.[%DATE% %TIME%] daily-production start run-root="%LS5_DAILY_RUN_ROOT%" >>"%LS5_DAILY_LOG%"
if defined LS5_DAILY_PROVIDER_DB goto :with_provider_db
"%PYTHON%" -X utf8 -B tools\daily_production.py --run-root "%LS5_DAILY_RUN_ROOT%" >"%RUN_OUT%" 2>&1
goto :ran
:with_provider_db
"%PYTHON%" -X utf8 -B tools\daily_production.py --run-root "%LS5_DAILY_RUN_ROOT%" --provider-db "%LS5_DAILY_PROVIDER_DB%" >"%RUN_OUT%" 2>&1
:ran
set "CODE=%ERRORLEVEL%"
type "%RUN_OUT%" >>"%LS5_DAILY_LOG%"
type "%RUN_OUT%"
echo.[%DATE% %TIME%] daily-production exit=%CODE% >>"%LS5_DAILY_LOG%"
if not "%CODE%"=="0" echo.[%DATE% %TIME%] daily-production blocked-or-failed exit=%CODE% (see the message above) >>"%LS5_DAILY_LOG%"
del "%RUN_OUT%" >nul 2>&1
exit /b %CODE%
