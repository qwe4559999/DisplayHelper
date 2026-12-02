@echo off
cd /d "%~dp0.."
setlocal
set "APP=%~dp0.."
set "PYW=%APP%\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=%APP%\runtime\pythonw.exe"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$app = '%APP%';" ^
  "$title = 'Display Helper';" ^
  "$idPath = Join-Path $app 'configs\identity.json';" ^
  "if (Test-Path $idPath) {" ^
  "  try {" ^
  "    $id = Get-Content $idPath -Raw -Encoding UTF8 | ConvertFrom-Json;" ^
  "    if ($id.title -and $id.title.Trim()) { $title = $id.title.Trim() }" ^
  "  } catch {}" ^
  "}" ^
  "$safe = ($title -replace '[\\/:*?\"<>|]', '_');" ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) ($safe + '.lnk');" ^
  "$s = $ws.CreateShortcut($lnk);" ^
  "$s.TargetPath = '%PYW%';" ^
  "$s.Arguments = '-OO \"' + (Join-Path $app 'launcher.py') + '\" --start';" ^
  "$s.WorkingDirectory = $app;" ^
  "$customIcon = Join-Path $app 'patch\assets\app_icon.ico';" ^
  "$s.IconLocation = if (Test-Path $customIcon) { $customIcon } else { ($env:SystemRoot + '\System32\desk.cpl,0') };" ^
  "$s.Save();" ^
  "Write-Host ('shortcut created: ' + $lnk)"

pause
