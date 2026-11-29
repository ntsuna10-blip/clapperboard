@echo off
setlocal
rem Tell Uninstall.ps1 that this process owns the launcher: cmd.exe can
rem delete the running batch file, but the batch then cannot read its next line.
set "CLAPPERBOARD_UNINSTALL_LAUNCHER=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install\Uninstall.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" exit /b %RC%
rem Uninstall.ps1 removed every program file except this launcher, which cmd.exe
rem keeps open while the batch runs. (goto) closes the batch context so the file
rem can be deleted without deferring the delete to a timer: a timed delete of
rem this path would also delete the Uninstall.cmd of an install started against
rem the same root right after uninstall returns.
( goto ) 2>nul & del /f /q "%~f0" & exit /b 0
