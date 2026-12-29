<#
.SYNOPSIS
    Zero-complexity launcher for Solid Engine v2 on Windows.
    Auto-bootstraps venv/npm if needed, starts PostgreSQL (pgvector) and Redis locally
    in .solid_runtime/, then Backend + Worker + Watcher + UI,
    and opens a standalone borderless app window via Edge/Chrome (--app mode).
.EXAMPLE
    Double-click SolidEngine.bat   (recommended)
    .\start.ps1 -AppMode
#>
param(
    [switch]$AppMode = $true
)

$ErrorActionPreference = "Stop"
# The library that runs small models reports its use unless told not to (as backend/app/config.py).
$env:ORT_DISABLE_TELEMETRY = "1"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"
if ($RootDir -match 'OneDrive|Dropbox|Google Drive|My Drive') {
    Write-Host "WARNING: this app folder is inside a cloud-synced folder. The database inside it can be synced or damaged. Move it out (see the Dashboard card)." -ForegroundColor Yellow
}
$LogDir = Join-Path $RootDir ".solid_logs"
$PidFile = Join-Path $LogDir "pids.json"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$PortsFile = Join-Path $LogDir "ports.json"
# The ports are chosen at start (a busy one is skipped); ports.json holds the ones in use.
function Set-AppPorts {
    $script:ApiPort = 8000
    $script:UiPort = 5173
    if (Test-Path $PortsFile) {
        try {
            $ports = Get-Content $PortsFile -Raw | ConvertFrom-Json
            $script:ApiPort = [int]$ports.api_port
            $script:UiPort = [int]$ports.ui_port
        } catch {}
    }
    $script:AppUrl = "http://localhost:$($script:UiPort)"
    $script:HealthUrl = "http://localhost:$($script:ApiPort)/api/health"
}
Set-AppPorts
# The dashboard's Stop button creates this file (see backend/app/services/app_control.py).
$StopFile = Join-Path $LogDir "stop.request"
$ProgressPreference = "SilentlyContinue"

# A start from a shell must say the same things as the popup, so every message also goes to the
# console and .solid_logs\launcher.log. SOLID_NO_POPUP=1 is for runs where nobody can click: a
# popup would wait for ever, so none is shown.
function Show-Message {
    param([string]$Text, [int]$Seconds = 0, [int]$Icon = 48)
    Write-Host $Text
    try { Add-Content -Path (Join-Path $LogDir "launcher.log") -Value "$(Get-Date -Format s) $Text" }
    catch {}  # a locked log must not stop the popup
    if ($env:SOLID_NO_POPUP -eq "1") { return }
    (New-Object -ComObject WScript.Shell).Popup($Text, $Seconds, "Solid Engine", $Icon) | Out-Null
}

function Test-Url {
    param([string]$Url, [string]$Expected)
    try { return (Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 3).Content -match $Expected }
    catch { return $false }
}

function Test-AppReady {
    (Test-Url $HealthUrl '"pgvector"') -and (Test-Url $AppUrl "Solid Engine")
}

function Open-AppWindow {
    $browsers = @(
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe"
    )
    $found = $browsers | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($found) {
        Start-Process -FilePath $found -ArgumentList "--app=$AppUrl"
    } else {
        Start-Process $AppUrl
    }
}

# Only one launcher at a time. Opening the shortcut again just shows the app.
$Mutex = New-Object System.Threading.Mutex($false, "Local\SolidEngineLauncher")
try { $OwnsMutex = $Mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $OwnsMutex = $true }
if (Test-AppReady) {
    Write-Host "Solid Engine is already running." -ForegroundColor Green
    if ($AppMode) { Open-AppWindow }
    exit 0
}
if (-not $OwnsMutex) {
    Show-Message "Solid Engine is still starting or stopping. A new start opens its window when ready." 8 64
    exit 0
}

# A double-clicked shortcut closes its window on errors, so say what went wrong.
trap {
    Write-Host $_ -ForegroundColor Red
    Show-Message "Solid Engine did not start.`n`n$_`n`nLogs: $LogDir" 0 16
    $Mutex.ReleaseMutex()
    exit 1
}

# 0. Tools a fresh Windows PC needs (Find-Python checks py launcher, standard paths, and python >= 3.11).
if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue) -and -not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "Node.js was not found. Install Node.js 22 LTS from nodejs.org, then start again."
}
$nodeText = (& node --version 2>$null) -replace '^v', ''
$nodeParts = if ($nodeText) { $nodeText.Split('.') | ForEach-Object { [int]$_ } } else { @(0, 0) }
if ($nodeParts[0] -lt 22 -or ($nodeParts[0] -eq 22 -and $nodeParts[1] -lt 12)) {
    Write-Host "WARNING: Node.js $nodeText found. Node.js 22.12 or newer (22 LTS) is needed to run the screens. Install it from nodejs.org." -ForegroundColor Yellow
}

# 1. Ensure .env exists
$EnvPath = Join-Path $RootDir ".env"
if (-not (Test-Path $EnvPath)) {
    Copy-Item (Join-Path $RootDir ".env.example") $EnvPath
    Write-Warning "Created .env from .env.example. Add DEEPSEEK_API_KEY and ANTHROPIC_API_KEY when ready."
}

# 2. First-run auto-setup for Python venv & frontend node_modules
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$VenvUvicorn = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
$VenvArq = Join-Path $BackendDir ".venv\Scripts\arq.exe"

function Find-Python {
    # The local database package has wheels for Python 3.11 and 3.12 only (until it is replaced).
    foreach ($ver in @("3.12", "3.11")) {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            $exe = (& py "-$ver" -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe)) { return $exe.Trim() }
        }
        $tag = $ver.Replace(".", "")
        foreach ($base in @("$env:LOCALAPPDATA\Programs\Python", $env:ProgramFiles)) {
            if ($base) {
                $candidate = Join-Path $base "Python$tag\python.exe"
                if (Test-Path $candidate) { return $candidate }
            }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        & python -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info < (3, 13) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { return "python" }
    }
    throw "Python 3.11 or 3.12 was not found (Python 3.13 and newer do not work yet). Install Python 3.12 from python.org and start again."
}

$FreshVenv = -not (Test-Path $VenvPython)
if ($FreshVenv) {
    $BasePython = Find-Python
    Write-Host "[Setup] Creating Python virtual environment using $BasePython..." -ForegroundColor Cyan
    Push-Location $BackendDir
    try {
        & $BasePython -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Failed to create Python virtual environment." }
        & ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
        if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip inside backend\.venv." }
    } finally {
        Pop-Location
    }
}

# Install the libraries on the first start and after an update; nothing happens otherwise.
Push-Location $BackendDir
try {
    if (-not $FreshVenv) {
        & $VenvPython scripts\local_services.py check-running
        if ($LASTEXITCODE -ne 0) { throw "Solid Engine was not closed properly (see the message above)." }
    }
    & $VenvPython scripts\refresh_libs.py
    if ($LASTEXITCODE -ne 0) { throw "The app's libraries could not be updated (see the message above)." }
} finally {
    Pop-Location
}

# 3. Start local PostgreSQL + Redis (.solid_runtime/)
Write-Host "[1/5] Starting PostgreSQL (pgvector) and Redis..." -ForegroundColor Cyan
Push-Location $BackendDir
try {
    & $VenvPython scripts\local_services.py start
    if ($LASTEXITCODE -ne 0) { throw "The local database or Redis did not start (see messages above)." }
} finally {
    Pop-Location
}

Write-Host "[2/5] Checking the database (a copy is made before any change)..." -ForegroundColor Cyan
Push-Location $BackendDir
try {
    & $VenvPython scripts\migrate.py
    if ($LASTEXITCODE -eq 3) {
        throw "The database could not be copied, so it was not updated and is unchanged. The black window says why and what to do."
    }
    if ($LASTEXITCODE -ne 0) { throw "The database could not be updated. The black window says why." }
} finally {
    Pop-Location
}

# 4. Pick free ports for the API and the screen
Push-Location $BackendDir
try {
    Remove-Item $PortsFile -Force -ErrorAction SilentlyContinue
    & $VenvPython scripts\local_services.py ports
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $PortsFile)) { throw "No free port was found for the app (see the message above)." }
} finally {
    Pop-Location
}
Set-AppPorts
$PortWas = @{ API_PORT = $env:API_PORT; UI_PORT = $env:UI_PORT }
$env:API_PORT = "$ApiPort"
$env:UI_PORT = "$UiPort"

# 5. Launch FastAPI, ARQ, Watchdog, and Vite
Remove-Item $StopFile -Force -ErrorAction SilentlyContinue
$env:SOLID_STOP_FILE = $StopFile
$procs = @()
try {
    Write-Host "[3/5] Starting FastAPI server..." -ForegroundColor Cyan
    $apiProc = Start-Process -FilePath $VenvUvicorn `
        -ArgumentList "app.main:app", "--port", "$ApiPort", "--loop", "app.event_loop:new_event_loop" `
        -WorkingDirectory $BackendDir `
        -RedirectStandardOutput (Join-Path $LogDir "fastapi.out.log") `
        -RedirectStandardError (Join-Path $LogDir "fastapi.err.log") `
        -NoNewWindow -PassThru
    $procs += @{ name = "fastapi"; pid = $apiProc.Id; proc = $apiProc }

    Write-Host "[4/5] Starting ARQ Worker & Watchdog Monitor..." -ForegroundColor Cyan
    $arqProc = Start-Process -FilePath $VenvArq `
        -ArgumentList "app.workers.arq_worker.WorkerSettings" `
        -WorkingDirectory $BackendDir `
        -RedirectStandardOutput (Join-Path $LogDir "arq.out.log") `
        -RedirectStandardError (Join-Path $LogDir "arq.err.log") `
        -NoNewWindow -PassThru
    $procs += @{ name = "arq"; pid = $arqProc.Id; proc = $arqProc }

    $watchProc = Start-Process -FilePath $VenvPython `
        -ArgumentList "-m", "app.watcher.daemon" `
        -WorkingDirectory $BackendDir `
        -RedirectStandardOutput (Join-Path $LogDir "watcher.out.log") `
        -RedirectStandardError (Join-Path $LogDir "watcher.err.log") `
        -NoNewWindow -PassThru
    $procs += @{ name = "watcher"; pid = $watchProc.Id; proc = $watchProc }

    Write-Host "[5/5] Starting Control Center UI..." -ForegroundColor Cyan
    $uiProc = Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm run dev" `
        -WorkingDirectory $FrontendDir `
        -RedirectStandardOutput (Join-Path $LogDir "frontend.out.log") `
        -RedirectStandardError (Join-Path $LogDir "frontend.err.log") `
        -NoNewWindow -PassThru
    $procs += @{ name = "frontend"; pid = $uiProc.Id; proc = $uiProc }

    # stop.ps1 closes a part only when its number, start time and program all still match.
    ($procs | ForEach-Object {
        $started = ""
        $program = ""
        try { $started = [string]$_.proc.StartTime.ToUniversalTime().Ticks; $program = $_.proc.Path } catch {}
        @{ name = $_.name; pid = $_.pid; started = $started; path = $program }
    }) | ConvertTo-Json | Set-Content $PidFile -Encoding UTF8

    # Open the window only once the server and the UI answer, so it does not show errors.
    Write-Host "Waiting for the app to be ready (this can take a minute or two)..." -ForegroundColor Cyan
    $deadline = (Get-Date).AddMinutes(4)
    while (-not (Test-AppReady)) {
        if ($apiProc.HasExited -or $uiProc.HasExited) { throw "A part of the app stopped while starting." }
        if ((Get-Date) -gt $deadline) { throw "The app did not answer within 4 minutes." }
        Start-Sleep -Seconds 1
    }
    if ($AppMode) { Open-AppWindow }
    Write-Host ""
    Write-Host "Solid Engine v2 is running at $AppUrl (Swagger: http://localhost:$ApiPort/docs)" -ForegroundColor Green
    Write-Host "Keep this window minimized. To stop: Stop app on the dashboard, Ctrl+C here, or StopSolidEngine.bat." -ForegroundColor Yellow

    # stop.ps1 removes the PID file; leave then, so this window cannot later stop a newer session.
    while ((Test-Path $PidFile) -and -not (Test-Path $StopFile)) { Start-Sleep -Seconds 1 }
}
finally {
    Write-Host "`nStopping Solid Engine v2 services..." -ForegroundColor Yellow
    foreach ($entry in $procs) {
        try {
            if ($entry.proc -and -not $entry.proc.HasExited) {
                # /T also stops the child processes (launcher .exe -> python, npm -> node).
                cmd /c "taskkill /PID $($entry.pid) /T /F >nul 2>&1"
            }
        } catch {}
    }
    Remove-Item $PidFile, $StopFile, $PortsFile -Force -ErrorAction SilentlyContinue
    $env:API_PORT = $PortWas.API_PORT
    $env:UI_PORT = $PortWas.UI_PORT
    & $VenvPython (Join-Path $BackendDir "scripts\local_services.py") stop
    Write-Host "Stopped cleanly." -ForegroundColor Green
    $Mutex.ReleaseMutex()
}
