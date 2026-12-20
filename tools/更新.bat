@echo off
setlocal
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1
set PYTHONDONTWRITEBYTECODE=1

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "runtime\python.exe" set "PY=runtime\python.exe"
if not defined PY goto noruntime

if not exist "src\" goto doinit
if not exist ".update_manifest.json" goto doinit

echo === 1/2 check upstream ===
"%PY%" -u -OO patch\updater.py --check
echo.
echo === 2/2 apply (backup + selfcheck + auto rollback) ===
"%PY%" -u -OO patch\updater.py --apply
if errorlevel 1 goto failed
echo.
echo [ok] done
pause
exit /b 0

:doinit
echo === initializing upstream files (including assets) ===
"%PY%" -u -OO patch\updater.py --init
if errorlevel 1 goto failed
echo.
echo [ok] init done
pause
exit /b 0

:noruntime
echo [x] Python runtime not found. Run the installer inside tools\ first.
pause
exit /b 1

:failed
echo.
echo [x] update failed and was rolled back. See log above.
pause
exit /b 1
