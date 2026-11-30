@echo off
rem Double-click to open the desktop app from the code in this folder,
rem to try changes before they're pushed. Uses your normal games and drills.
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
    echo No .venv folder found. Set it up once with:
    echo   python -m venv .venv
    echo   .venv\Scripts\pip install -r requirements.txt pywebview
    pause
    exit /b 1
)
start "" .venv\Scripts\pythonw.exe ChessTrainer.pyw
