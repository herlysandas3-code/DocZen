@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

if "%HOST%"=="" set HOST=127.0.0.1
if "%PORT%"=="" set PORT=8000

echo Starting Doczen Documentary AI Studio at http://%HOST%:%PORT% ...
".venv\Scripts\python.exe" -m uvicorn app.main:app --host %HOST% --port %PORT% --reload
pause
