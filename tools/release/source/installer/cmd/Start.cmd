@echo off
setlocal
set "ROOT=%~dp0"
if not exist "%ROOT%install.json" (
  echo Not installed here. Run Install.cmd first, then Start.cmd from the install root.
  exit /b 1
)
"%ROOT%runtime\python\python.exe" -Es -X utf8 -B "%ROOT%bin\clapperboard.py" start %*
exit /b %ERRORLEVEL%
