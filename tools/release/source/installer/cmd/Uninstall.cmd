@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install\Uninstall.ps1" %*
set "RC=%ERRORLEVEL%"
exit /b %RC%
