# Stop NCE DOWNLOADER only. Does NOT touch V3.
$pidFile = "E:\New\NCE DOWNLOADER\logs\pipeline.pid"
if (-not (Test-Path $pidFile)) {
    Write-Host "NCE not running (no pipeline.pid)"
    exit 0
}
$id = (Get-Content $pidFile | Select-Object -First 1).Trim()
Stop-Process -Id ([int]$id) -Force -ErrorAction SilentlyContinue
Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
Write-Host "Stopped NCE DOWNLOADER PID $id"
