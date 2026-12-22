<#
.SYNOPSIS
  One-time backend setup on Windows: venv, dependencies, .env, database migration.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup_backend.ps1
  powershell -ExecutionPolicy Bypass -File scripts\setup_backend.ps1 -RunTests
#>
param([switch]$RunTests)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root 'backend'
$Venv = Join-Path $Backend '.venv'
$Py = Join-Path $Venv 'Scripts\python.exe'

function Fail($msg) { Write-Host "[FAIL] $msg" -ForegroundColor Red; exit 1 }
function Ok($msg) { Write-Host "[ OK ] $msg" -ForegroundColor Green }

# 1. Python >= 3.11
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { Fail 'Python not found. Install Python 3.11+ from https://www.python.org/downloads/windows/ (tick "Add to PATH").' }
$version = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$version -lt [version]'3.11') { Fail "Python $version found; 3.11+ required." }
Ok "Python $version"

# 2. Virtual environment
if (-not (Test-Path $Py)) {
    Write-Host 'Creating virtual environment...'
    & python -m venv $Venv
    if ($LASTEXITCODE -ne 0) { Fail 'venv creation failed' }
}
Ok "venv: $Venv"

# 3. Dependencies
& $Py -m pip install --upgrade pip --quiet
& $Py -m pip install -r (Join-Path $Backend 'requirements.txt') --quiet
if ($LASTEXITCODE -ne 0) { Fail 'pip install failed' }
Ok 'dependencies installed'

# 4. .env
$EnvFile = Join-Path $Backend '.env'
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $Backend '.env.example') $EnvFile
    Ok 'created backend\.env from .env.example  (add your free API keys there)'
} else { Ok 'backend\.env already exists (left unchanged)' }

# 5. Database migration
Push-Location $Backend
try {
    & $Py -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { Fail 'database migration failed' }
    Ok 'database migrated to latest schema'
    if ($RunTests) {
        & $Py -m pytest -q
        if ($LASTEXITCODE -ne 0) { Fail 'unit tests failed' }
        Ok 'unit tests passed'
    }
} finally { Pop-Location }

Write-Host "`nSetup complete. Start the app with:  powershell -ExecutionPolicy Bypass -File scripts\start.ps1" -ForegroundColor Cyan
