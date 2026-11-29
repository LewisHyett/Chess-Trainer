@echo off
rem Double-click menu for the chess opening trainer.
cd /d "%~dp0"
rem Your Chess.com username is kept in user.txt (not published, see .gitignore)
set USER=
if exist user.txt set /p USER=<user.txt
if "%USER%"=="" (
    set /p USER=Your Chess.com username:
)
if not exist user.txt (echo %USER%)>user.txt

:menu
cls
echo Chess opening trainer
echo.
echo   1  Get new games + analyse
echo   2  Drill (opens browser, close this window to stop)
echo   3  Report (weakest openings, repeat mistakes)
echo   4  Opening tree as Black
echo   5  Opening tree as White
echo   6  Review a specific game (opens browser)
echo   7  Quit
echo.
set choice=
set /p choice=Pick a number:

if "%choice%"=="1" python -m trainer sync --chesscom %USER%
if "%choice%"=="2" (
    python -m trainer serve
)
if "%choice%"=="3" python -m trainer report
if "%choice%"=="4" call :tree black
if "%choice%"=="5" call :tree white
if "%choice%"=="6" (
    start "" /b cmd /c "timeout /t 2 >nul & start http://127.0.0.1:8000/review"
    python -m trainer serve --no-browser
)
if "%choice%"=="7" exit /b
echo.
pause
goto menu

:tree
set start=
echo Moves to zoom in on, e.g. e4 c6 (or just press Enter for all):
set /p start=
python -m trainer tree --color %1 --start "%start%"
exit /b
