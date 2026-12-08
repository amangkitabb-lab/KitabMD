@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist .env (
 copy /Y ".env.example" ".env" >nul
 echo [INFO] Membuat konfigurasi .env privat.
)
if not exist .venv (
 py -3 -m venv .venv
 if errorlevel 1 (echo [ERROR] Python 3 tidak tersedia. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt
if errorlevel 1 (echo [ERROR] Instalasi pustaka gagal. & pause & exit /b 1)
powershell.exe -NoProfile -Command "try { $c = New-Object Net.Sockets.TcpClient('127.0.0.1',8000); $c.Close(); exit 1 } catch { exit 0 }"
if errorlevel 1 (
 echo [ERROR] Port 8000 sudah dipakai. Tutup KitabMD lama terlebih dahulu.
 pause
 exit /b 1
)
python start_kitabmd.py
if errorlevel 1 (
 echo [ERROR] Server KitabMD berhenti. Silakan buka logs\server.log untuk diagnosis.
)
echo.
pause
