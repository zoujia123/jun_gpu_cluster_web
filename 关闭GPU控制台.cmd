@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "RC=0"
title GPU console - stop

rem ===========================================================================
rem  KEEP THIS FILE PURE ASCII. cmd.exe mis-parses multibyte characters in
rem  batch files (breaks with and without a UTF-8 BOM). The Chinese banner is
rem  printed by _stop_console.ps1 instead, which reads _help_stop.txt as
rem  explicit UTF-8 -- `type` duplicated every character under chcp 65001.
rem
rem  Set GPUQC_NOPAUSE=1 to skip the final pause.
rem ===========================================================================

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0_stop_console.ps1" %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" echo   [OK] done.
if "%RC%"=="3" echo   [i]  nothing was running.
if "%RC%"=="1" echo   [!!] something is still up, see above.
echo.
if not defined GPUQC_NOPAUSE pause
endlocal & exit /b %RC%
