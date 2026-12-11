<#
.SYNOPSIS
    Stops any running Solid Engine v2 services started by start.ps1.
.EXAMPLE
    .\stop.ps1
    .\stop.ps1 -StopDocker
#>
param(
    [switch]$StopDocker
)

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $RootDir ".solid_logs\pids.json"

if (Test-Path $PidFile) {
    $entries = Get-Content $PidFile | ConvertFrom-Json
    foreach ($entry in $entries) {
        try {
            Stop-Process -Id $entry.pid -Force -ErrorAction SilentlyContinue
            Write-Host "Stopped $($entry.name) (PID $($entry.pid))" -ForegroundColor Yellow
        } catch {}
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "No active pids.json found in .solid_logs." -ForegroundColor DarkGray
}

if ($StopDocker) {
    Push-Location $RootDir
    docker compose down
    Pop-Location
    Write-Host "Docker containers stopped." -ForegroundColor Green
}
