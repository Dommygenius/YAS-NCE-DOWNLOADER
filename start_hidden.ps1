<#
    NCE DOWNLOADER hidden launcher. Does NOT touch V3.
    cd "E:\New\NCE DOWNLOADER"
    .\start_hidden.ps1 -FreshStart
#>

[CmdletBinding()]
param(
    [string]$Start = "",
    [string]$End = "",
    [switch]$FreshStart,
    [switch]$SkipBackfill,
    [switch]$DownloadOnly
)

$ErrorActionPreference = "Stop"

# Short path avoids space bug: E:\New\NCE DOWNLOADER -> E:\New\NCEDOW~1
$fso = New-Object -ComObject Scripting.FileSystemObject
$root = $fso.GetFolder($PSScriptRoot).ShortPath
Set-Location -Path $root

$logs = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
$pidFile    = Join-Path $root "logs\pipeline.pid"
$outLog     = Join-Path $root "logs\pipeline_stdout.log"
$errLog     = Join-Path $root "logs\pipeline_stderr.log"

if (-not (Test-Path $venvPython)) {
    throw "Virtual environment missing. Run .\run.ps1 first."
}

$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[$stamp] Starting (short path: $root)" | Set-Content $outLog -Encoding utf8
"" | Set-Content $errLog -Encoding utf8

if (Test-Path $pidFile) {
    $oldPid = (Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($oldPid -match '^\d+$') {
        $proc = Get-Process -Id ([int]$oldPid) -ErrorAction SilentlyContinue
        if ($proc) {
            Write-Host "Already running PID $oldPid"
            exit 0
        }
    }
}

$runner = Join-Path $root "backfill_date_range.py"

if ($SkipBackfill) {
    $script = Join-Path $root "backend\run.py"
    if (-not (Test-Path $script)) { $script = Join-Path $root "app.py" }
    $pyArgs = @("`"$script`"")
} elseif ($FreshStart) {
    $pyArgs = @("`"$runner`"", "--fresh-start")
    if ($Start) { $pyArgs += @("--start", $Start) }
    if ($End) { $pyArgs += @("--end", $End) }
} elseif ($DownloadOnly) {
    if (-not $Start) { $Start = "20260628" }
    if (-not $End) { $End = (Get-Date -Format "yyyyMMdd") }
    $pyArgs = @("`"$runner`"", "--start", $Start, "--end", $End, "--download-only", "--no-resume")
} else {
    if (-not $Start) { $Start = "20260623" }
    if (-not $End) { $End = (Get-Date -Format "yyyyMMdd") }
    $pyArgs = @("`"$runner`"", "--start", $Start, "--end", $End)
}

$env:KPI_DASHBOARD_PORT = "5001"
$argString = $pyArgs -join ' '

$p = Start-Process -FilePath $venvPython `
    -ArgumentList $argString `
    -WorkingDirectory $root `
    -WindowStyle Hidden `
    -RedirectStandardOutput $outLog `
    -RedirectStandardError $errLog `
    -PassThru

$p.Id | Set-Content $pidFile -Encoding ascii
Write-Host "Started hidden PID $($p.Id)"
Write-Host "Short path: $root"
Write-Host "Dashboard: http://localhost:5001"
