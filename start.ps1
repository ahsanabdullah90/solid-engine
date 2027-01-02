<#
.SYNOPSIS
    Zero-complexity launcher for Solid Engine v2 on Windows.
    Checks Node.js, makes .env and the Python environment if needed, then runs the app through its
    supervisor (backend/scripts/run_app.py): libraries, PostgreSQL (pgvector) and Redis in
    .solid_runtime/, the API (which also serves the screens), worker and watcher, and a standalone
    window via Edge/Chrome (--app mode).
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
    # The API serves the screens too. UiPort is for `npm run dev` during development.
    $script:AppUrl = "http://localhost:$($script:ApiPort)"
    $script:HealthUrl = "http://localhost:$($script:ApiPort)/api/health"
}
Set-AppPorts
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
    throw "Node.js was not found. Install Node.js 24 LTS from nodejs.org, then start again."
}
$nodeText = (& node --version 2>$null) -replace '^v', ''
$nodeParts = if ($nodeText) { $nodeText.Split('.') | ForEach-Object { [int]$_ } } else { @(0, 0) }
if ($nodeParts[0] -lt 22 -or ($nodeParts[0] -eq 22 -and $nodeParts[1] -lt 12)) {
    Write-Host "WARNING: Node.js $nodeText found. Node.js 22.12 or newer is needed to run the screens. Install Node.js 24 LTS from nodejs.org." -ForegroundColor Yellow
}

# 1. Ensure .env exists
$EnvPath = Join-Path $RootDir ".env"
if (-not (Test-Path $EnvPath)) {
    Copy-Item (Join-Path $RootDir ".env.example") $EnvPath
    Write-Warning "Created .env from .env.example. Add DEEPSEEK_API_KEY and ANTHROPIC_API_KEY when ready."
}

# 2. First-run auto-setup for Python venv & frontend node_modules
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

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

if (-not (Test-Path $VenvPython)) {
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

# A first start that was cut off can leave the environment without pip, which every later step needs.
& $VenvPython -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('pip') else 1)"
if ($LASTEXITCODE -ne 0) {
    & $VenvPython -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) { throw "The Python environment is incomplete. Delete the folder backend\.venv and start again." }
}

# 3. The rest is the supervisor's: libraries, database, Redis, the app's parts, the window, the stop.
# It is run by the Python the environment was made from, with the environment named: the
# environment's own python.exe only hands over to it, and Windows ends that go-between as soon as
# this window is closed, taking the app with it before anything could be stopped.
$Python = $VenvPython
$HomeLine = Get-Content (Join-Path $BackendDir ".venv\pyvenv.cfg") -Encoding UTF8 -ErrorAction SilentlyContinue |
    Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
if ($HomeLine) {
    $Base = Join-Path ($HomeLine -replace '^\s*home\s*=\s*', '').Trim() "python.exe"
    if (Test-Path -LiteralPath $Base) { $Python = $Base }
}
$Options = @("scripts\run_app.py", "start")
if (-not $AppMode) { $Options += "--no-window" }
$NamedWas = $env:__PYVENV_LAUNCHER__
if ($Python -ne $VenvPython) { $env:__PYVENV_LAUNCHER__ = $VenvPython }
Push-Location -LiteralPath $BackendDir
try {
    & $Python @Options
    $Code = $LASTEXITCODE
}
finally {
    Pop-Location
    $env:__PYVENV_LAUNCHER__ = $NamedWas
}
# 1 and 4: the supervisor has said why itself (a small window on Windows, and its log).
if (@(0, 1, 4) -notcontains $Code) {
    throw "The app ended unexpectedly (code $Code)."
}
$Mutex.ReleaseMutex()
exit $Code
