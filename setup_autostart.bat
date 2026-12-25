@echo off
chcp 65001 >nul

:: Voice PC Bot - Autostart Setup
:: Automatically detects the folder where this script is located.
:: When moving the bot folder to a new PC/location, just run this file again.

set "BOT_DIR=%~dp0"
set "PS1_FILE=%BOT_DIR%setup_autostart.ps1"

if not exist "%PS1_FILE%" (
    echo [ERROR] setup_autostart.ps1 not found in this folder.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1_FILE%"
if errorlevel 1 (
    echo.
    echo [ERROR] Autostart setup failed.
    pause
    exit /b 1
)

echo.
pause
