<#
.SYNOPSIS
    打包便携版：自带 Python 运行时，目标机器不用装 Python

.DESCRIPTION
    产物：
        <Out>\          解压即用
        <Out>.zip       分发用压缩包

    包内只有 启动.bat 需要双击，它拉起 launcher.py（GUI）。

    注意：生成的 .bat 必须是 **纯 ASCII + CRLF**。
    cmd.exe 在中文系统上按 GBK 解析 .bat，UTF-8 中文会被拆成乱码命令；
    只有 LF 换行时连 if(...) 块都会解析错。最后有一道自检拦这个问题。

.EXAMPLE
    pwsh -File tools\打包便携版.ps1
#>
param(
    [string]$Out = "",
    [string]$Zip = "",
    [string]$Python = "",
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"
$src = Split-Path $PSScriptRoot -Parent
if (-not $Out) { $Out = Join-Path $src "dist\DisplayHelper-portable" }
if (-not [IO.Path]::IsPathRooted($Out)) { $Out = [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $Out)) }
if (-not $Zip) { $Zip = "$Out.zip" }
if (-not [IO.Path]::IsPathRooted($Zip)) { $Zip = [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $Zip)) }

if (-not $Python) {
    $venvPy = Join-Path $src ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        $Python = (& $venvPy -c "import sys; print(sys.base_prefix)").Trim()
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $Python = (& py -3.13 -c "import sys; print(sys.base_prefix)" 2>$null).Trim()
    }
    if (-not $Python -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $Python = (& python -c "import sys; print(sys.base_prefix)").Trim()
    }
}
if (-not $Python -or -not (Test-Path (Join-Path $Python "python.exe"))) {
    throw "未找到可用的基础 Python 安装目录，请通过 -Python 参数指定。"
}

$sevenZip = (Get-Command 7z.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
if (-not $sevenZip -and (Test-Path "C:\Program Files\7-Zip\7z.exe")) {
    $sevenZip = "C:\Program Files\7-Zip\7z.exe"
}

function Step($text) { Write-Host "`n=== $text ===" -ForegroundColor Cyan }

Step "0/6 清理输出目录"
if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force $Out | Out-Null

Step "1/6 复制 Python 运行时（排除 site-packages，避免带上全局包）"
robocopy $Python "$Out\runtime" /E /NFL /NDL /NJH /NJS /MT:16 `
    /XD "site-packages" "test" "idlelib" "Doc" "Tools" "tcl" "__pycache__" | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy runtime 失败 exit=$LASTEXITCODE" }

Step "2/6 复制应用本体"
robocopy $src $Out /E /NFL /NDL /NJH /NJS /MT:16 `
    /XD ".venv" ".git" "dist" "ok_templates" "ok_import" "assets_backup" `
        "logs" "screenshots" "configs" "cache" ".update_backup" `
        "docs" "readme" "tests" ".github" ".agents" ".codex" "tools" "__pycache__" | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy app 失败 exit=$LASTEXITCODE" }
if (-not (Test-Path (Join-Path $Out ".update_manifest.json"))) {
    Write-Warning "打包目录缺少 .update_manifest.json，便携版首次点击更新可能会全量拉取上游文件。"
}

Step "3/6 复制依赖（直接从 .venv 拷，不联网）"
robocopy "$src\.venv\Lib\site-packages" "$Out\runtime\Lib\site-packages" /E /NFL /NDL /NJH /NJS /MT:16 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy site-packages 失败 exit=$LASTEXITCODE" }

Step "4/6 编译原生启动器 DisplayHelper.exe + 生成备用启动脚本"
& (Join-Path $PSScriptRoot "build_exe.ps1") -OutPath (Join-Path $Out "DisplayHelper.exe")
$launch = @'
@echo off
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist "runtime\pythonw.exe" goto missing
start "" "%~dp0runtime\pythonw.exe" -OO "%~dp0launcher.py" --start
exit /b 0

:missing
echo [x] runtime\ is incomplete, please extract the package again.
pause
exit /b 1
'@
$ascii = [Text.ASCIIEncoding]::new()
[IO.File]::WriteAllText("$Out\启动.bat", ($launch -replace "`r?`n", "`r`n"), $ascii)

Step "5/6 冒烟测试（不进 GUI）"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONDONTWRITEBYTECODE = "1"

Push-Location $Out
& "$Out\runtime\python.exe" -OO -c "import sys, ok, cv2, PySide6, launcher; print('runtime:', sys.prefix); print('launcher import ok')"
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "依赖导入失败" }

$env:OKWW_BOOT_TEST = "1"
$env:QT_QPA_PLATFORM = "offscreen"
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& "$Out\runtime\python.exe" -OO stealth_main.py 2>&1 | Select-Object -Last 5
$code = $LASTEXITCODE
$ErrorActionPreference = $prevEap
Pop-Location
Remove-Item Env:OKWW_BOOT_TEST -ErrorAction SilentlyContinue
Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
if ($code -ne 0) { throw "启动冒烟测试失败 exit=$code" }

Step "5.5/6 清掉冒烟测试产生的运行时文件 + 校验 bat 编码"
foreach ($junk in @("configs", "logs", "screenshots", "cache", ".update_backup")) {
    $path = Join-Path $Out $junk
    if (Test-Path $path) { Remove-Item -Recurse -Force $path }
}

$bat = Join-Path $Out "启动.bat"
$bytes = [IO.File]::ReadAllBytes($bat)
$nonAscii = ($bytes | Where-Object { $_ -gt 127 }).Count
$text = [Text.Encoding]::ASCII.GetString($bytes)
$bareLf = ([regex]::Matches($text, "(?<!`r)`n")).Count
if ($nonAscii -ne 0 -or $bareLf -ne 0) {
    throw "启动.bat 编码不合格：非 ASCII=$nonAscii 裸LF=$bareLf（必须纯 ASCII + CRLF）"
}
Write-Host "启动.bat 编码检查通过（纯 ASCII / CRLF）" -ForegroundColor Green

Step "6/6 打包"
if ($SkipZip) { Write-Host "跳过压缩"; return }
if (Test-Path $Zip) { Remove-Item -Force $Zip }
if ($sevenZip) {
    & $sevenZip a -tzip -mx=3 -mmt=on $Zip "$Out\*" | Select-Object -Last 2
} else {
    Compress-Archive -Path "$Out\*" -DestinationPath $Zip -CompressionLevel Optimal
}
if (Test-Path $Zip) {
    $mb = [math]::Round((Get-Item $Zip).Length / 1MB, 1)
    Write-Host "`n完成：$Zip  ($mb MB)" -ForegroundColor Green
}
