<#
.SYNOPSIS
    Download all Python wheels needed for offline install (run on a PC WITH internet).

.DESCRIPTION
    Creates .\offline_packages with every dependency wheel for Windows Python 3.12.
    Copy that folder to the offline server, then run .\run.ps1 there.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\prepare_offline_packages.ps1
#>

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$wheelDir = Join-Path $repoRoot "offline_packages"
$requirements = Join-Path $repoRoot "requirements.txt"

if (-not (Test-Path $requirements)) {
    throw "Missing requirements.txt in $repoRoot"
}

$python = $null
foreach ($p in @(
    "C:\Program Files\Python312\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
)) {
    if (Test-Path $p) { $python = $p; break }
}
if (-not $python) {
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { $python = $cmd.Source }
}
if (-not $python) {
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        & $py.Source -3 -m pip --version *> $null
        if ($LASTEXITCODE -eq 0) { $python = "$($py.Source) -3" }
    }
}

if (-not $python) {
    throw "Python 3.12 not found. Install from https://www.python.org/downloads/"
}

Write-Host "Using: $python" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $wheelDir | Out-Null

Write-Host "Downloading wheels to: $wheelDir" -ForegroundColor Cyan
Write-Host "(This requires internet. Copy the folder to the offline server when done.)" -ForegroundColor DarkGray

if ($python -match '\s') {
  $parts = $python -split '\s+', 2
  & $parts[0] $parts[1] -m pip download -r $requirements -d $wheelDir --only-binary=:all:
} else {
  & $python -m pip download -r $requirements -d $wheelDir --only-binary=:all:
}

$count = @(Get-ChildItem $wheelDir -Filter *.whl).Count
Write-Host ""
Write-Host "Done: $count wheel file(s) in offline_packages" -ForegroundColor Green
Write-Host ""
Write-Host "Next steps:" -ForegroundColor Yellow
Write-Host "  1. Copy folder to offline server:" -ForegroundColor White
Write-Host "     $wheelDir" -ForegroundColor White
Write-Host '  2. On offline server: cd "E:\New\NCE DOWNLOADER" ; .\run.ps1' -ForegroundColor White
