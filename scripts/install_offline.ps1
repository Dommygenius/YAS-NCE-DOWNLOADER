$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$wheelDir = Join-Path $repoRoot "offline_packages"
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
$requirementsFile = Join-Path $repoRoot "requirements.txt"

if (-not (Test-Path $venvPython)) {
    throw "Virtual environment not found at .venv. Create it first: python -m venv .venv"
}

if (-not (Test-Path $wheelDir)) {
    throw "Missing offline wheel folder: $wheelDir"
}

if (-not (Test-Path $requirementsFile)) {
    throw "Missing requirements file: $requirementsFile"
}

Write-Host "Installing offline dependencies from $wheelDir ..."
& $venvPython -m pip install --no-index --find-links "$wheelDir" -r "$requirementsFile"

Write-Host "Validating critical imports ..."
& $venvPython -c "import pyodbc, pandas, flask, paramiko; print('Offline dependencies OK')"

Write-Host "Done. You can now run: .\.venv\Scripts\python.exe app.py"
