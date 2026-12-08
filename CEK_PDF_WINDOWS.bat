@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
 echo [ERROR] Jalankan run.bat dulu untuk memasang Python dependencies.
 pause
 exit /b 1
)
.venv\Scripts\python.exe diagnosa_pdf.py
if errorlevel 1 echo [INFO] Periksa pesan di atas untuk alasan kegagalan.
pause
