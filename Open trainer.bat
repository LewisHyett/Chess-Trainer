@echo off
rem Double-click to open the trainer in your browser. Close this window to stop it.
cd /d "%~dp0"
python -m trainer serve
