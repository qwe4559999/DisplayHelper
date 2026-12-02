@echo off
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"

if exist "runtime\pythonw.exe" goto portable
if exist ".venv\Scripts\pythonw.exe" goto dev

echo [x] Python runtime not found.
echo     dev build : run the installer inside tools\ first
echo     portable  : make sure the runtime\ folder exists
echo.
pause
exit /b 1

:portable
start "" "%~dp0runtime\pythonw.exe" -OO "%~dp0launcher.py" --start
exit /b 0

:dev
start "" "%~dp0.venv\Scripts\pythonw.exe" -OO "%~dp0launcher.py" --start
exit /b 0
