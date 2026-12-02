@echo off
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set PYTHONDONTWRITEBYTECODE=1

if not exist ".venv\Scripts\python.exe" goto noruntime

if not exist "src\" goto doinit
if not exist ".update_manifest.json" goto doinit

echo === 1/2 check upstream ===
".venv\Scripts\python.exe" -OO patch\updater.py --check
echo.
echo === 2/2 apply (backup + selfcheck + auto rollback) ===
".venv\Scripts\python.exe" -OO patch\updater.py --apply --skip-assets
if errorlevel 1 goto failed
echo.
echo [ok] done
pause
exit /b 0

:doinit
echo === initializing upstream files (including assets) ===
".venv\Scripts\python.exe" -OO patch\updater.py --init
if errorlevel 1 goto failed
echo.
echo [ok] init done
pause
exit /b 0

:noruntime
echo [x] .venv not found. Run the installer inside tools\ first.
pause
exit /b 1

:failed
echo.
echo [x] update failed and was rolled back. See log above.
pause
exit /b 1
