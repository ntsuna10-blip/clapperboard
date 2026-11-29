@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install\Install.ps1" %*
exit /b %ERRORLEVEL%
