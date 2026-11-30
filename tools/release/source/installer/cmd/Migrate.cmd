@echo off
setlocal
rem One-shot migration of an install made by an older Clapperboard package
rem (for example a shipped 2.1.3/2.1.4/2.1.5 root) onto this package's control
rem script, journaled updater and metadata. Run from the extracted new package:
rem   Migrate.cmd <installed-root> [<package-dir>]
rem Close the Studio backend first. Data, plugins and projects are kept.
set "PKG=%~dp0"
"%PKG%runtime\python\python.exe" -Es -X utf8 -B "%PKG%bin\clapperboard.py" migrate %*
exit /b %ERRORLEVEL%
