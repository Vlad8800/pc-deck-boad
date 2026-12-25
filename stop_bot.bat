@echo off
chcp 65001 >nul

echo Stopping PC Deck Bot and cloudflared...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { (($_.Name -in @('pythonw.exe','python.exe')) -and ($_.CommandLine -like '*main.py*')) -or (($_.Name -eq 'cloudflared.exe') -and ($_.CommandLine -like '*127.0.0.1*')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo Done.
pause
