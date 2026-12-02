<#
.SYNOPSIS
    编译纯原生 C# WinExe 启动器 DisplayHelper.exe（无黑框、零 PyInstaller/Nuitka 壳）。

.EXAMPLE
    pwsh -File tools\build_exe.ps1
    pwsh -File tools\build_exe.ps1 -OutPath .\dist\DisplayHelper.exe
#>
param(
    [string]$OutPath = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
if (-not $OutPath) {
    $OutPath = Join-Path $root "dist\DisplayHelper.exe"
} elseif (-not [IO.Path]::IsPathRooted($OutPath)) {
    $OutPath = [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $OutPath))
}

$outDir = Split-Path $OutPath -Parent
if ($outDir -and -not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Force $outDir | Out-Null
}

$cscCandidates = @(
    "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"
)
$csc = $cscCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $csc) {
    throw "未找到 .NET Framework 4 csc.exe"
}

$src = Join-Path $PSScriptRoot "launcher_stub.cs"
if (-not (Test-Path $src)) {
    throw "未找到源码: $src"
}

$cscArgs = @("/nologo", "/target:winexe", "/optimize+", "/platform:anycpu", "/out:$OutPath")
$icon = Join-Path $root "patch\assets\app_icon.ico"
if (Test-Path $icon) {
    $cscArgs += "/win32icon:$icon"
}
$cscArgs += $src

& $csc @cscArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutPath)) {
    throw "csc.exe 编译失败 (exit=$LASTEXITCODE)"
}

$kb = [math]::Round((Get-Item $OutPath).Length / 1KB, 1)
Write-Host "已生成原生启动器: $OutPath ($kb KB)" -ForegroundColor Green
