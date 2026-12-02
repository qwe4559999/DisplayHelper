<#
.SYNOPSIS
    使用 WiX Toolset (v4/v5) 构建每用户免提权 MSI 安装包。

.EXAMPLE
    pwsh -File tools\build_msi.ps1 -Version 1.0.0
#>
param(
    [string]$Version = "1.0.0",
    [string]$StageDir = "",
    [string]$Out = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
if (-not $StageDir) { $StageDir = Join-Path $root "dist\DisplayHelper-portable" }
if (-not [IO.Path]::IsPathRooted($StageDir)) { $StageDir = [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $StageDir)) }
if (-not $Out) { $Out = Join-Path $root "dist\DisplayHelper-v$Version-setup.msi" }
if (-not [IO.Path]::IsPathRooted($Out)) { $Out = [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $Out)) }

if (-not (Get-Command wix -ErrorAction SilentlyContinue)) {
    throw "未找到 wix CLI (WiX v4/v5)。请先安装: dotnet tool install --global wix"
}

if (-not (Test-Path (Join-Path $StageDir "DisplayHelper.exe"))) {
    Write-Host "未检测到完整打包目录，先执行打包便携版.ps1 -SkipZip ..." -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot "打包便携版.ps1") -Out $StageDir -SkipZip
}

$outDir = Split-Path $Out -Parent
if ($outDir -and -not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Force $outDir | Out-Null
}
if (Test-Path $Out) { Remove-Item -Force $Out }

$wxs = Join-Path $PSScriptRoot "installer.wxs"
$wixArgs = @(
    "build", $wxs,
    "-arch", "x64",
    "-sice:ICE38", "-sice:ICE64", "-sice:ICE91",
    "-d", "ProductVersion=$Version",
    "-d", "StageDir=$StageDir",
    "-o", $Out
)
$iconCandidates = @(
    (Join-Path $StageDir "patch\assets\app_icon.ico"),
    (Join-Path $root "patch\assets\app_icon.ico")
)
$iconPath = $iconCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iconPath) {
    $wixArgs += @("-d", "IconPath=$iconPath")
}

& wix @wixArgs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Out)) {
    throw "wix build 失败 (exit=$LASTEXITCODE)"
}

$mb = [math]::Round((Get-Item $Out).Length / 1MB, 1)
Write-Host "已生成 MSI 安装包: $Out ($mb MB)" -ForegroundColor Green
