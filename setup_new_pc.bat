@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ================================================
echo   PC Deck Bot - Setup for Windows
echo ================================================
echo.

:: 1. Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python was not found in PATH.
    echo Install Python 3.12+ from https://www.python.org/downloads/
    echo Be sure to check "Add python.exe to PATH" during installation.
    pause
    exit /b 1
)

:: 2. Create virtual environment & install dependencies
if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
)

echo [2/4] Installing dependencies from requirements.txt...
".venv\Scripts\python.exe" -m pip install --no-input --retries 5 --timeout 30 -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Check your internet connection and retry.
    pause
    exit /b 1
)

:: 3. Prepare .env if missing
if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [INFO] Created .env from .env.example.
        echo        Edit .env and fill in TELEGRAM_BOT_TOKEN and ALLOWED_USER_IDS before using the bot.
    )
)

:: 4. Install cloudflared if missing (required for Telegram Mini App HTTPS tunnel)
where cloudflared >nul 2>&1
if errorlevel 1 (
    if not exist "C:\Program Files (x86)\cloudflared\cloudflared.exe" (
        if not exist "C:\Program Files\cloudflared\cloudflared.exe" (
            echo [3/4] Installing cloudflared for the Telegram Mini App tunnel...
            winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
        )
    )
) else (
    echo [3/4] cloudflared is already installed.
)

:: 5. Register silent Windows autostart
echo [4/4] Configuring Windows autostart...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_autostart.ps1"

echo.
echo ================================================
echo   Setup complete!
echo ================================================
echo Next steps:
echo   1. Fill in TELEGRAM_BOT_TOKEN and ALLOWED_USER_IDS in .env
echo   2. Run run_bot.bat to start the bot in the background
echo.
pause
