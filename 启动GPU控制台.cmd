@echo off
chcp 65001 >nul
cd /d "%~dp0"
title GPU console

rem  KEEP THIS FILE PURE ASCII. cmd.exe mis-parses multibyte characters in
rem  batch files (breaks both with and without a UTF-8 BOM). See README.md.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] python not found in PATH.
    echo         Install Python, or edit this file to point at your interpreter.
    pause
    exit /b 2
)

echo Starting the GPU console ...
python server.py
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo [ERROR] the console exited with code %RC%.
    pause
)
exit /b %RC%
