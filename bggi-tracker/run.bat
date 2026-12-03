@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv" (
    echo Creating Python virtual environment (.venv)...
    python -m venv .venv
)

call .venv\Scripts\activate.bat
echo Installing dependencies...
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

echo.
echo =========================================================
echo   BGGI Qualification Tracker running at:
echo   http://127.0.0.1:8000
echo =========================================================
echo.

start "" "http://127.0.0.1:8000"
uvicorn app:app --host 127.0.0.1 --port 8000
