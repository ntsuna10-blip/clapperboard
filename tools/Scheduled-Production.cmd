@echo off
rem Studio-free scheduled production wrapper for Windows Task Scheduler.
rem Contract: cd to the repository root, resolve the interpreter, forward CLI
rem arguments (or LS5_SCHEDULED_* defaults), keep UTF-8 output, propagate the
rem exact exit code. This file stays ASCII-only so any console code page parses it.
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHON=%LS5_PYTHON%"
if not defined PYTHON set "PYTHON=python"
if not exist "%PYTHON%" set "PYTHON=python"
if not "%~1"=="" goto :custom
if not defined LS5_SCHEDULED_DATA_DIR set "LS5_SCHEDULED_DATA_DIR=data"
if not defined LS5_SCHEDULED_SOURCE_DIR set "LS5_SCHEDULED_SOURCE_DIR=data\scheduled-source"
if not defined LS5_SCHEDULED_OUT_ROOT set "LS5_SCHEDULED_OUT_ROOT=data\scheduled-production"
"%PYTHON%" -X utf8 -B tools\scheduled_production.py --data-dir "%LS5_SCHEDULED_DATA_DIR%" --source-dir "%LS5_SCHEDULED_SOURCE_DIR%" --out-root "%LS5_SCHEDULED_OUT_ROOT%"
goto :done
:custom
"%PYTHON%" -X utf8 -B tools\scheduled_production.py %*
:done
exit /b %ERRORLEVEL%
