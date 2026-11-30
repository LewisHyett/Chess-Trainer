@echo off
rem Builds dist\Chess Trainer.exe (a single file you can copy anywhere).
cd /d "%~dp0"
python -m pip install -r requirements.txt pywebview pyinstaller || exit /b 1
python -m PyInstaller --noconfirm --onefile --windowed --name "Chess Trainer" ^
    --icon trainer/static/icon.ico ^
    --add-data "trainer/static;trainer/static" ^
    --add-data "trainer/book;trainer/book" ^
    ChessTrainer.pyw
echo.
echo Built: dist\Chess Trainer.exe
