@echo off
chcp 65001 >nul
cd /d "%~dp0"

:: Create virtual environment if not exists
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment and installing libraries...
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --no-input -r requirements.txt
)

:: Stop any previous instance so the latest code is always started
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { (($_.Name -in @('pythonw.exe','python.exe')) -and ($_.CommandLine -like '*main.py*')) -or (($_.Name -eq 'cloudflared.exe') -and ($_.CommandLine -like '*127.0.0.1*')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul

:: Start bot in background without console window (pythonw.exe)
start "" /B ".venv\Scripts\pythonw.exe" main.py

echo Bot started in background (no console window).
echo To stop the bot, run stop_bot.bat or terminate pythonw.exe process in Task Manager.
