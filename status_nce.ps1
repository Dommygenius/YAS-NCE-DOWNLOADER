# Status for NCE DOWNLOADER only. Does NOT touch V3.
$pidFile = "E:\New\NCE DOWNLOADER\logs\pipeline.pid"
if (-not (Test-Path $pidFile)) {
    Write-Host "NCE DOWNLOADER: not running"
    exit 0
}
$id = (Get-Content $pidFile | Select-Object -First 1).Trim()
$proc = Get-Process -Id ([int]$id) -ErrorAction SilentlyContinue
if ($proc) {
    Write-Host "NCE DOWNLOADER: running PID $id"
    Write-Host "Dashboard: http://localhost:5001"
    try {
        $r = Invoke-WebRequest -Uri "http://localhost:5001/api/stats" -UseBasicParsing -TimeoutSec 5
        Write-Host "API: OK (HTTP $($r.StatusCode))"
    } catch {
        Write-Host "API: starting up or not ready yet"
    }
} else {
    Write-Host "NCE DOWNLOADER: stale pid $id (not running)"
}
