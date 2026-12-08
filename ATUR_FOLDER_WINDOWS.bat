@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0ATUR_FOLDER_WINDOWS.ps1"
echo.
echo Setelah mengatur folder, restart run.bat agar pengaturan terbaca.
pause
