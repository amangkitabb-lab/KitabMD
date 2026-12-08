@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "TESSDATA_PREFIX=%~dp0tessdata"
if exist "C:\Program Files\Tesseract-OCR\tesseract.exe" (
  "C:\Program Files\Tesseract-OCR\tesseract.exe" --list-langs
) else (
  tesseract --list-langs
)
echo.
echo Jika terlihat ara, KitabMD sudah memiliki model bahasa Arab.
if exist .venv\Scripts\python.exe .venv\Scripts\python.exe -c "from converter import tesseract_installed; print('OCR Arab siap:', tesseract_installed())"
pause
