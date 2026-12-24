@echo off
cd /d "%~dp0"
set "TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe"
if exist "%~dp0tessdata\jpn.traineddata" set "TESSDATA_PREFIX=%~dp0tessdata"
if not exist ".venv\Scripts\python.exe" (
  echo .venv folder not found. Please run the installation first.
  pause
  exit /b 1
)
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8010"
".venv\Scripts\python.exe" -m uvicorn server.orders_demo:app --host 127.0.0.1 --port 8010
pause
