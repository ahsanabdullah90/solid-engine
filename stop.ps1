<#
.SYNOPSIS
    Stops Solid Engine v2: asks the running app to stop and waits for it. What an older
    launcher started, or an app that will not stop, is closed from the list in .solid_logs.
.EXAMPLE
    .\stop.ps1
#>

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $RootDir ".solid_logs\pids.json"
$VenvPython = Join-Path $RootDir "backend\.venv\Scripts\python.exe"

# Windows gives a finished program's number to a new one, so the number alone proves nothing.
function Test-SavedProcess {
    param($Entry, [datetime]$ListWritten)
    try {
        $process = Get-Process -Id $Entry.pid -ErrorAction Stop
        if ($Entry.started) {
            if ([string]$process.StartTime.ToUniversalTime().Ticks -ne $Entry.started) { return $false }
            return (-not $Entry.path) -or ($process.Path -eq $Entry.path)
        }
        # A list from an older launcher holds numbers only. Ours were running when it was written,
        # so whatever started later is something else.
        return $process.StartTime.ToUniversalTime() -le $ListWritten
    } catch { return $false }  # gone, or not ours to read
}

$listWritten = $null
$entries = @()
if (Test-Path $PidFile) {
    $listWritten = (Get-Item $PidFile).LastWriteTimeUtc
    $entries = @(Get-Content $PidFile -Raw -Encoding UTF8 | ConvertFrom-Json | ForEach-Object { $_ })
}

# An older launcher's list names no supervisor, and there is then nobody to ask.
$Older = $entries.Count -gt 0 -and @($entries | Where-Object { $_.name -eq "supervisor" }).Count -eq 0
$Asked = -not $Older -and (Test-Path $VenvPython)
if ($Asked) {
    & $VenvPython (Join-Path $RootDir "backend\scripts\run_app.py") stop
}

if (Test-Path $PidFile) {
    foreach ($entry in $entries) {
        if (-not (Test-SavedProcess $entry $listWritten)) {
            Write-Host "$($entry.name) had already ended; nothing was closed for PID $($entry.pid)" -ForegroundColor DarkGray
            continue
        }
        try {
            # /T also stops the child processes (launcher .exe -> python, npm -> node).
            cmd /c "taskkill /PID $($entry.pid) /T /F >nul 2>&1"
            Write-Host "Stopped $($entry.name) (PID $($entry.pid))" -ForegroundColor Yellow
        } catch {}
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
} elseif (-not $Asked) {
    Write-Host "No active pids.json found in .solid_logs." -ForegroundColor DarkGray
}

# The database and Redis an older launcher left running.
if (Test-Path $VenvPython) {
    & $VenvPython (Join-Path $RootDir "backend\scripts\local_services.py") stop
}
