<#
.SYNOPSIS
  Checks the local environment (Python, Node.js, Git, Docker, AI providers), starts the
  backend (with its built-in job worker) and the frontend, and prints the URLs.
.PARAMETER NoFrontend
  Start only the backend.
.PARAMETER Production
  Build the web app once and let the backend serve it: one process, one address
  (http://localhost:<Port>), no development server. Still bound to this computer only.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Production -Port 8010
#>
param([int]$Port = 8000, [switch]$NoFrontend, [switch]$Production)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root 'backend'
$Frontend = Join-Path $Root 'frontend'
$Py = Join-Path $Backend '.venv\Scripts\python.exe'
$failures = @()

function Ok($m) { Write-Host "[ OK ] $m" -ForegroundColor Green }
function Warn($m) { Write-Host "[WARN] $m" -ForegroundColor Yellow }
function Bad($m) { Write-Host "[FAIL] $m" -ForegroundColor Red }

function Get-ToolVersion($exe, [string[]]$argv) {
    $cmd = Get-Command $exe -ErrorAction SilentlyContinue
    if (-not $cmd) { return $null }
    try { return ((& $cmd.Source @argv 2>$null) | Select-Object -First 1) } catch { return $null }
}

function Test-Port($hostName, $portNumber) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { return $client.ConnectAsync($hostName, $portNumber).Wait(1000) -and $client.Connected }
    catch { return $false } finally { $client.Dispose() }
}

Write-Host "`n=== Environment checks ===" -ForegroundColor Cyan

# 1. Python (backend venv)
if (Test-Path $Py) { Ok ("Python " + (& $Py -c "import sys; print(sys.version.split()[0])") + " (backend venv)") }
else { Bad 'backend venv missing - run: powershell -ExecutionPolicy Bypass -File scripts\setup_backend.ps1'; exit 1 }

# 2. Node.js / npm
$node = Get-ToolVersion 'node' @('--version')
if ($node) { Ok "Node.js $node" } else { Warn 'Node.js not found (needed for the frontend and for running Node.js projects): https://nodejs.org/' }

# 3. Git
$git = Get-ToolVersion 'git' @('--version')
if ($git) { Ok $git } else { Warn 'Git not found (needed for GitHub projects, checkpoints and rollback): https://git-scm.com/download/win' }

# 4. Docker
$docker = Get-ToolVersion 'docker' @('--version')
if ($docker) {
    $job = Start-Job { docker info --format '{{.ServerVersion}}' 2>$null }
    if (Wait-Job $job -Timeout 15) { $server = Receive-Job $job } else { $server = $null; Stop-Job $job }
    Remove-Job $job -Force
    if ($server) { Ok "$docker (daemon $server running): project code runs in isolated containers" }
    else { Warn "$docker installed but the daemon is NOT running - start Docker Desktop for isolated execution (otherwise each run must accept the restricted host runner)" }
} else { Warn 'Docker not found: project code can only run with the restricted host runner (each run asks for consent). Install: https://docs.docker.com/desktop/setup/install/windows-install/' }

# Redis (optional)
if (Test-Port 'localhost' 6379) { Ok 'Redis reachable on localhost:6379' }
else { Warn 'Redis not reachable (optional; the built-in local job worker is used)' }

function Install-FrontendPackages {
    if (Test-Path (Join-Path $Frontend 'node_modules')) { return $true }
    Write-Host 'Installing the frontend''s packages (first start only)...'
    Push-Location $Frontend
    try { & npm install --no-audit --no-fund | Out-Host; return ($LASTEXITCODE -eq 0) } finally { Pop-Location }
}

# Production mode: build the web app now; the backend serves it (SERVE_FRONTEND).
if ($Production) {
    Write-Host "`n=== Building the web app (production mode) ===" -ForegroundColor Cyan
    if (-not $node) { Bad 'Node.js is required to build the web app'; exit 1 }
    if (-not (Install-FrontendPackages)) { Bad 'npm install failed in frontend\'; exit 1 }
    Push-Location $Frontend
    try { & npm run build | Out-Host; $built = ($LASTEXITCODE -eq 0) } finally { Pop-Location }
    if (-not $built) { Bad 'The web app did not build - see the output above'; exit 1 }
    Ok 'Web app built (frontend\dist)'
    $env:SERVE_FRONTEND = 'true'
}

# 5. Start backend
Write-Host "`n=== Starting backend ===" -ForegroundColor Cyan
if (Test-Port '127.0.0.1' $Port) {
    Bad "Port $Port is already in use (the backend already running, or another program/container) - stop it or start with -Port 8010"
    exit 1
}
$backendProc = Start-Process -FilePath $Py -WorkingDirectory $Backend -PassThru `
    -ArgumentList @('-m', 'uvicorn', 'app.main:create_app', '--factory', '--host', '127.0.0.1', '--port', "$Port")
Remove-Item Env:SERVE_FRONTEND -ErrorAction SilentlyContinue   # only the backend process needed it
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if ($backendProc.HasExited) { break }
    try {
        $h = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
        if ($h.status -eq 'ok') { $healthy = $true; break }
    } catch { }
}
if ($healthy) { Ok "Backend running (PID $($backendProc.Id))" }
else {
    Bad 'Backend failed to become healthy - check the backend window for errors'
    $failures += 'backend'
}

# AI providers (checked through the running backend so keys never leave it)
if ($healthy) {
    Write-Host "`n=== AI providers ===" -ForegroundColor Cyan
    try {
        $status = Invoke-RestMethod "http://127.0.0.1:$Port/api/ai/status?refresh=true" -TimeoutSec 60
        foreach ($p in $status.providers) {
            $line = "{0,-11} {1}" -f $p.name, $(if ($p.available) { 'available' } else { "unavailable: $($p.error)" })
            if ($p.available) { Ok $line } else { Warn $line }
        }
        if (-not $status.any_available) {
            Warn 'No AI provider available. Add a free key to backend\.env (GEMINI_API_KEY / GROQ_API_KEY) or install Ollama. Non-AI features still work.'
        }
    } catch { Warn "Could not query AI status: $($_.Exception.Message)" }
}

# 6. Worker
Write-Host "`n=== Worker ===" -ForegroundColor Cyan
Ok 'Background jobs (generation, cloning, modification, execution) run in the backend''s built-in local worker; no separate window needed'

# 7. Frontend
Write-Host "`n=== Frontend ===" -ForegroundColor Cyan
if ($Production) { if ($healthy) { Ok "Served by the backend on http://localhost:$Port (no separate window)" } }
elseif ($NoFrontend) { Warn 'Frontend skipped (-NoFrontend)' }
elseif (-not $node) { Bad 'Node.js is required for the frontend'; $failures += 'frontend' }
elseif (Test-Port '127.0.0.1' 5173) { Warn 'Port 5173 is already in use - is the frontend already running?' }
else {
    if (-not (Install-FrontendPackages)) { Bad 'npm install failed in frontend\'; $failures += 'frontend' }
    if (-not ($failures -contains 'frontend')) {
        $env:AIAB_BACKEND_URL = "http://127.0.0.1:$Port"   # the dev server's /api proxy follows -Port
        Start-Process -FilePath 'cmd.exe' -WorkingDirectory $Frontend -ArgumentList '/k', 'npm run dev'
        $up = $false
        for ($i = 0; $i -lt 40; $i++) { Start-Sleep -Milliseconds 500; if (Test-Port '127.0.0.1' 5173) { $up = $true; break } }
        if ($up) { Ok 'Frontend running on http://localhost:5173' } else { Bad 'Frontend did not start - check its window'; $failures += 'frontend' }
    }
}

Write-Host "`n=== URLs ===" -ForegroundColor Cyan
if ($Production) { Write-Host "Application : http://localhost:$Port" }
elseif (-not $NoFrontend) { Write-Host "Application : http://localhost:5173" }
Write-Host "Backend API : http://localhost:$Port"
Write-Host "API docs    : http://localhost:$Port/docs"
Write-Host "Health      : http://localhost:$Port/api/health"
if ($failures.Count) { Bad ("Failures: " + ($failures -join ', ')); exit 1 }
Write-Host "`nClose the backend window (or Stop-Process -Id $($backendProc.Id)) to stop it." -ForegroundColor Cyan
