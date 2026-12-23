@echo off
setlocal
title AI model download kit
rem Double-click this file to download the models listed in models.json.
rem Options go after the name, for example:
rem   START-HERE.cmd -Dest E:\AI-Models
rem   START-HERE.cmd -DryRun
pushd "%~dp0"
set "PSEXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PSEXE%" set "PSEXE=powershell.exe"
"%PSEXE%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0download-models.ps1" %*
set "RC=%ERRORLEVEL%"
popd
echo.
pause
exit /b %RC%
