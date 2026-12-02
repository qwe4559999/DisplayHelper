@echo off
cd /d "%~dp0.."
title Display Helper selfcheck
set PYTHONIOENCODING=utf-8
set PYTHONDONTWRITEBYTECODE=1

if not exist ".venv\Scripts\python.exe" (
    echo [x] .venv not found. Run the installer inside tools\ first.
    pause
    exit /b 1
)

echo === patch selfcheck ===
".venv\Scripts\python.exe" -OO patch\selfcheck.py
echo.
pause