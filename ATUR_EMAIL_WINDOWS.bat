@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ATUR_EMAIL_WINDOWS.ps1"
if errorlevel 1 (
 echo.
 echo [GAGAL] Konfigurasi email tidak disimpan. Periksa pesan di atas.
 pause
 exit /b 1
)
echo.
echo [BERHASIL] Pengaturan tersimpan secara lokal. Restart run.bat.
pause
exit /b 0
