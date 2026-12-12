<#
.SYNOPSIS
    Zero-complexity launcher for Solid Engine v2 on Windows.
    Auto-bootstraps venv/npm if needed, starts Docker + Backend + Worker + Watcher + UI,
    and opens a standalone borderless app window via Edge/Chrome (--app mode).
.EXAMPLE
    Double-click SolidEngine.bat   (recommended)
    .\start.ps1 -AppMode
#>
param(
    [switch]$AppMode = $true
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"
$LogDir = Join-Path $RootDir ".solid_logs"
$PidFile = Join-Path $LogDir "pids.json"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# 1. Ensure .env exists
$EnvPath = Join-Path $RootDir ".env"
if (-not (Test-Path $EnvPath)) {
    Copy-Item (Join-Path $RootDir ".env.example") $EnvPath
    Write-Warning "Created .env from .env.example. Add DEEPSEEK_API_KEY and ANTHROPIC_API_KEY when ready."
}

# 2. First-run auto-setup for Python venv & frontend node_modules
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$VenvAlembic = Join-Path $BackendDir ".venv\Scripts\alembic.exe"
$VenvUvicorn = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
$VenvArq = Join-Path $BackendDir ".venv\Scripts\arq.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[Setup] Creating Python virtual environment and installing backend packages..." -ForegroundColor Cyan
    Push-Location $BackendDir
    python -m venv .venv
    & ".\.venv\Scripts\pip.exe" install --upgrade pip
    & ".\.venv\Scripts\pip.exe" install -e ".[dev]"
    Pop-Location
}

if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Host "[Setup] Installing frontend packages..." -ForegroundColor Cyan
    Push-Location $FrontendDir
    npm install
    Pop-Location
}

# 3. Start Docker Compose and wait for Postgres + Redis health
Write-Host "[1/5] Starting PostgreSQL (pgvector) and Redis..." -ForegroundColor Cyan
Push-Location $RootDir
docker compose up -d
Pop-Location

$dbHealth = $null
for ($i = 0; $i -lt 30; $i++) {
    $dbHealth = docker inspect --format "{{.State.Health.Status}}" solid_engine_db 2>$null
    $redisHealth = docker inspect --format "{{.State.Health.Status}}" solid_engine_redis 2>$null
    if ($dbHealth -eq "healthy" -and $redisHealth -eq "healthy") { break }
    Start-Sleep -Seconds 2
}
if ($dbHealth -ne "healthy") {
    throw "PostgreSQL container (solid_engine_db) did not become healthy. Check 'docker compose logs db'."
}

Write-Host "[2/5] Applying database migrations (alembic upgrade head)..." -ForegroundColor Cyan
Push-Location $BackendDir
try {
    & $VenvAlembic upgrade head
    if ($LASTEXITCODE -ne 0) {
        throw "Alembic migration failed (exit code $LASTEXITCODE). If this database was previously initialized without Alembic, run 'alembic stamp head' once inside backend/."
    }
} finally {
    Pop-Location
}

# 4. Launch FastAPI, ARQ, Watchdog, and Vite
$procs = @()
try {
    Write-Host "[3/5] Starting FastAPI server..." -ForegroundColor Cyan
    $apiProc = Start-Process -FilePath $VenvUvicorn `
        -ArgumentList "app.main:app", "--port", "8000" `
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

    ($procs | ForEach-Object { @{ name = $_.name; pid = $_.pid } }) | ConvertTo-Json | Set-Content $PidFile

    # Wait briefly for Vite to listen, then open borderless desktop app window
    Start-Sleep -Seconds 3
    $AppUrl = "http://localhost:5173"
    if ($AppMode) {
        $browsers = @(
            "$env:ProgramFiles(x86)\Microsoft\Edge\Application\msedge.exe",
            "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
            "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "$env:ProgramFiles(x86)\Google\Chrome\Application\chrome.exe"
        )
        $found = $browsers | Where-Object { Test-Path $_ } | Select-Object -First 1
        if ($found) {
            Start-Process -FilePath $found -ArgumentList "--app=$AppUrl"
        } else {
            Start-Process $AppUrl
        }
    }

    Write-Host ""
    Write-Host "Solid Engine v2 is running at $AppUrl (Swagger: http://localhost:8000/docs)" -ForegroundColor Green
    Write-Host "Keep this window minimized. Press Ctrl+C (or run StopSolidEngine.bat) to stop cleanly." -ForegroundColor Yellow

    while ($true) { Start-Sleep -Seconds 2 }
}
finally {
    Write-Host "`nStopping Solid Engine v2 services..." -ForegroundColor Yellow
    foreach ($entry in $procs) {
        try {
            if ($entry.proc -and -not $entry.proc.HasExited) {
                Stop-Process -Id $entry.pid -Force -ErrorAction SilentlyContinue
            }
        } catch {}
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "Stopped cleanly." -ForegroundColor Green
}
