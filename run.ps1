<#
.SYNOPSIS
    Sets up the environment and runs the NCE Downloader / KPI import pipeline.

.DESCRIPTION
    - Ensures a working virtual environment (.venv) exists and is valid.
      If the venv is missing or broken (e.g. created on another machine),
      it is recreated using a Python interpreter found on this machine.
    - Installs the required Python dependencies. Uses local wheels in
      .\offline_packages when present (offline servers); otherwise pulls
      from PyPI.
    - Launches the backend pipeline which senses the NCE server, downloads
      every missing hourly KPI CSV, imports it into SQL Server, and serves
      the dashboard at http://localhost:5012.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\run.ps1
#>

[CmdletBinding()]
param(
    [switch]$Recreate,    # Force recreate the virtual environment
    [switch]$SkipInstall, # Skip the dependency install step
    [string]$Proxy        # Corporate proxy, e.g. http://user:pass@proxy.company.com:8080
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$venvDir       = Join-Path $PSScriptRoot ".venv"
$venvPython    = Join-Path $venvDir "Scripts\python.exe"
$requirements  = Join-Path $PSScriptRoot "requirements.txt"
$wheelDir      = Join-Path $PSScriptRoot "offline_packages"
$backendEntry  = Join-Path $PSScriptRoot "backend\run.py"
$legacyEntry   = Join-Path $PSScriptRoot "app.py"

function Get-PythonCandidates {
    # Each candidate is an array: the executable followed by any fixed args
    # (e.g. the py launcher needs "-3"). They are tried in order.
    $list = @()

    $paths = @(
        "D:\DevTools\Python312\python.exe",
        "C:\Program Files\Python312\python.exe",
        "C:\Program Files\Python311\python.exe",
        "C:\Program Files\Python310\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
    )

    # Ask the Windows launcher for every registered interpreter path.
    $pyExe = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyExe) {
        try {
            (& $pyExe.Source -0p 2>$null) | ForEach-Object {
                if ($_ -match '([A-Za-z]:\\[^\r\n]*python\.exe)') { $paths += $Matches[1] }
            }
        } catch { }
    }

    # python.exe on PATH, ignoring the Microsoft Store alias stub (it isn't a real interpreter).
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python -and $python.Source -notmatch 'WindowsApps') { $paths += $python.Source }

    foreach ($p in $paths) {
        if ($p -and (Test-Path $p) -and ($p -notmatch 'WindowsApps')) { $list += , @($p) }
    }

    # Last resort: the launcher itself (real installs respond to `py -3`).
    if ($pyExe) { $list += , @($pyExe.Source, "-3") }

    return $list
}

function Invoke-Python {
    # Calls a candidate (exe + fixed args) followed by extra arguments, splatting safely.
    param([string[]]$Candidate, [string[]]$ExtraArgs)
    $exe = $Candidate[0]
    $fixed = @()
    if ($Candidate.Count -gt 1) { $fixed = $Candidate[1..($Candidate.Count - 1)] }
    & $exe @fixed @ExtraArgs
}

function Find-SystemPython {
    $tried = @()
    foreach ($cand in Get-PythonCandidates) {
        $label = ($cand -join ' ')
        $tried += $label
        try {
            $out = (Invoke-Python -Candidate $cand -ExtraArgs @("--version") 2>&1 | Out-String).Trim()
            if ($out -match 'Python\s+3\.(1[0-9]|[2-9][0-9])') {
                Write-Host "Found Python: $label -> $out" -ForegroundColor DarkGray
                return , $cand
            }
        } catch {
            # try next candidate
        }
    }
    Write-Host "Tried these interpreters but none worked:" -ForegroundColor Yellow
    $tried | ForEach-Object { Write-Host "  - $_" -ForegroundColor Yellow }
    throw "No working Python 3.10+ interpreter found. Install Python from https://www.python.org/downloads/ (check 'Add to PATH') and re-run."
}

function Test-VenvPython {
    if (-not (Test-Path $venvPython)) { return $false }
    try {
        & $venvPython --version *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Test-CanReachPyPI {
    try {
        $r = Test-NetConnection -ComputerName pypi.org -Port 443 -WarningAction SilentlyContinue -ErrorAction SilentlyContinue
        return [bool]$r.TcpTestSucceeded
    } catch {
        return $false
    }
}

function Test-DependenciesInstalled {
    if (-not (Test-VenvPython)) { return $false }
    try {
        & $venvPython -c "import pyodbc, pandas, flask, paramiko" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Show-OfflineWheelInstructions {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Red
    Write-Host " OFFLINE SERVER: Python packages are not installed yet." -ForegroundColor Red
    Write-Host " This machine cannot reach PyPI (no internet / blocked)." -ForegroundColor Red
    Write-Host "============================================================" -ForegroundColor Red
    Write-Host ""
    Write-Host "On ANY Windows PC that HAS internet (Python 3.12 64-bit):" -ForegroundColor Yellow
    Write-Host '  cd "E:\New\NCE DOWNLOADER"' -ForegroundColor White
    Write-Host '  .\scripts\prepare_offline_packages.ps1' -ForegroundColor White
    Write-Host ""
    Write-Host "Copy the whole folder to THIS server:" -ForegroundColor Yellow
    Write-Host "  E:\New\NCE DOWNLOADER\offline_packages\" -ForegroundColor White
    Write-Host "  (must contain .whl files - about 22 wheels)" -ForegroundColor DarkGray
    Write-Host ""
    Write-Host "Then run again:" -ForegroundColor Yellow
    Write-Host '  cd "E:\New\NCE DOWNLOADER"' -ForegroundColor White
    Write-Host '  .\run.ps1' -ForegroundColor White
    Write-Host ""
}

# 1) Ensure a valid virtual environment.
if ($Recreate -and (Test-Path $venvDir)) {
    Write-Host "Removing existing virtual environment ..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $venvDir
}

if (-not (Test-VenvPython)) {
    if (Test-Path $venvDir) {
        Write-Host "Existing virtual environment is broken. Recreating ..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force $venvDir
    }
    $pythonCmd = Find-SystemPython
    Write-Host "Creating virtual environment with: $($pythonCmd -join ' ') -m venv .venv" -ForegroundColor Cyan
    Invoke-Python -Candidate $pythonCmd -ExtraArgs @("-m", "venv", "$venvDir")
    if (-not (Test-VenvPython)) {
        throw "Failed to create a working virtual environment at $venvDir"
    }
}

Write-Host ("Using Python: " + (& $venvPython --version)) -ForegroundColor Green

# 2) Install dependencies (skip if already installed).
if (-not $SkipInstall) {
    if (Test-DependenciesInstalled) {
        Write-Host "Dependencies already installed - skipping pip." -ForegroundColor Green
    } else {
        $wheelCount = 0
        if (Test-Path $wheelDir) {
            $wheelCount = @(Get-ChildItem -Path $wheelDir -Filter *.whl -ErrorAction SilentlyContinue).Count
        }
        $haveWheels = $wheelCount -gt 0

        if ($haveWheels) {
            Write-Host "Installing dependencies OFFLINE from $wheelCount wheel(s): $wheelDir" -ForegroundColor Cyan
            & $venvPython -m pip install --no-index --find-links "$wheelDir" -r "$requirements"
        } elseif ($Proxy) {
            Write-Host "Installing dependencies via proxy: $Proxy" -ForegroundColor Cyan
            & $venvPython -m pip install --proxy "$Proxy" -r "$requirements"
        } elseif (Test-CanReachPyPI) {
            Write-Host "Installing dependencies from PyPI ..." -ForegroundColor Cyan
            & $venvPython -m pip install --upgrade pip
            & $venvPython -m pip install -r "$requirements"
        } else {
            Show-OfflineWheelInstructions
            throw "Cannot install packages: no offline_packages wheels and no internet access to PyPI."
        }

        Write-Host "Validating critical imports ..." -ForegroundColor Cyan
        & $venvPython -c "import pyodbc, pandas, flask, paramiko; print('Dependencies OK')"
        if ($LASTEXITCODE -ne 0) {
            Show-OfflineWheelInstructions
            throw "Dependency validation failed after install."
        }
    }
}

# 3) Launch the pipeline (download + import all missing files + dashboard).
$entry = if (Test-Path $backendEntry) { $backendEntry } else { $legacyEntry }
Write-Host "Starting pipeline: $entry" -ForegroundColor Green
Write-Host "Dashboard will be available at http://localhost:5001" -ForegroundColor Green
& $venvPython $entry
