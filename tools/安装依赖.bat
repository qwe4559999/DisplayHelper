@echo off
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set PYTHONDONTWRITEBYTECODE=1

where python >nul 2>nul
if errorlevel 1 goto nopython

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] creating .venv ...
    python -m venv .venv
)

echo [2/4] upgrading pip ...
".venv\Scripts\python.exe" -m pip install -q --upgrade pip

if not exist "src\" (
    echo [3/4] fetching upstream runtime files ...
    ".venv\Scripts\python.exe" -m pip install -q requests
    ".venv\Scripts\python.exe" -OO patch\updater.py --init --no-selfcheck
    if errorlevel 1 goto failed
) else (
    echo [3/4] upstream src\ already present, skipping init
)

echo [4/4] installing requirements (1-3 min) ...
if exist "requirements.txt" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt -r requirements-stealth.txt
) else (
    ".venv\Scripts\python.exe" -m pip install -r requirements-stealth.txt
)
if errorlevel 1 goto failed

echo.
echo [ok] done. Double-click the root start bat to launch.
pause
exit /b 0

:nopython
echo [x] python not found. Install Python 3.12/3.13 and add it to PATH.
pause
exit /b 1

:failed
echo.
echo [x] install failed
pause
exit /b 1
