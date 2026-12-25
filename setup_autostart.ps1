# Voice PC Bot - Autostart Setup
# Automatically detects the folder where this script is located.
# Registers ONE clean silent autostart entry (HKCU Run) using pythonw.exe.

$BotDir = (Split-Path -Parent $MyInvocation.MyCommand.Path).TrimEnd('\')
$PythonW = Join-Path $BotDir ".venv\Scripts\pythonw.exe"
$MainPy = Join-Path $BotDir "main.py"
$StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
$RunRegPath = "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run"

Write-Host "========================================"
Write-Host "  Voice PC Bot - Autostart Setup"
Write-Host "========================================"
Write-Host ""
Write-Host "Bot folder: $BotDir"
Write-Host ""

if (-not (Test-Path $MainPy)) {
    Write-Host "[ERROR] main.py not found in $BotDir" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $PythonW)) {
    Write-Host "[ERROR] .venv\Scripts\pythonw.exe not found. Run setup_new_pc.bat first." -ForegroundColor Red
    exit 1
}

$CmdLine = "`"$PythonW`" `"$MainPy`""

# 1. Remove old/duplicate Startup folder shortcuts so only one instance starts at login
foreach ($legacyName in @("Voice PC Bot.lnk", "bot.exe.lnk", "PCBot.lnk")) {
    $legacyPath = Join-Path $StartupDir $legacyName
    if (Test-Path $legacyPath) {
        Remove-Item $legacyPath -Force -ErrorAction SilentlyContinue
        Write-Host "[CLEAN] Removed duplicate shortcut: $legacyName"
    }
}

# 2. Register a single clean Windows Registry Run entry (runs silently via pythonw.exe)
Set-ItemProperty -Path $RunRegPath -Name "VoicePCBot" -Value $CmdLine
Write-Host "[OK] Registered in HKCU Run: VoicePCBot -> $CmdLine" -ForegroundColor Green

# 3. Ensure Windows StartupApproved marks VoicePCBot as Enabled
$ApprovedPath = "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
if (-not (Test-Path $ApprovedPath)) {
    New-Item -Path $ApprovedPath -Force | Out-Null
}
Set-ItemProperty -Path $ApprovedPath -Name "VoicePCBot" -Value ([byte[]](2,0,0,0,0,0,0,0,0,0,0,0)) -Type Binary
Write-Host "[OK] StartupApproved enabled for VoicePCBot" -ForegroundColor Green

Write-Host ""
Write-Host "[DONE] Voice PC Bot will start silently with the latest version on every Windows login." -ForegroundColor Green
