<#
.SYNOPSIS
Starts both Caller-Agent local services (FastAPI backend + Vite React frontend) on Windows loopback.

.DESCRIPTION
Single documented Windows launch command after dependency setup.
Binds strictly to 127.0.0.1:8000 (backend) and 127.0.0.1:5173 (frontend).
Does not print or pass .env secret values to the browser.
Press Ctrl+C to stop both services cleanly.
#>
[CmdletBinding()]
param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$BackendPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "Node.js / npm is required. Install Node.js, then run: npm --prefix frontend install"
}
if (-not (Test-Path $BackendPython)) {
    throw "Backend environment missing. Run once: uv sync --project backend --python 3.12"
}
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    throw "Frontend dependencies missing. Run once: npm --prefix frontend install"
}

$env:CALLER_AGENT_HOST = "127.0.0.1"
$env:CALLER_AGENT_PORT = "$BackendPort"
$env:CALLER_AGENT_ALLOWED_ORIGINS = "http://127.0.0.1:$FrontendPort,http://localhost:$FrontendPort"

Write-Host "Starting Velora Finserve Caller-Agent (Local Simulation)..." -ForegroundColor Cyan
Write-Host "  Backend : http://127.0.0.1:$BackendPort/api/health"
Write-Host "  Frontend: http://127.0.0.1:$FrontendPort"
Write-Host "  Press Ctrl+C to stop both services."

$backendProc = $null
$frontendProc = $null

try {
    $backendArgs = @(
        "-m", "uvicorn", "app.main:app",
        "--host", "127.0.0.1",
        "--port", "$BackendPort"
    )
    $backendProc = Start-Process -FilePath $BackendPython -WorkingDirectory $BackendDir -ArgumentList $backendArgs -NoNewWindow -PassThru

    $npmCmd = (Get-Command npm.cmd -ErrorAction SilentlyContinue).Source
    if (-not $npmCmd) {
        $npmCmd = "npm"
    }
    $frontendArgs = @(
        "run", "dev", "--",
        "--host", "127.0.0.1",
        "--port", "$FrontendPort",
        "--strictPort"
    )
    $frontendProc = Start-Process -FilePath $npmCmd -WorkingDirectory $FrontendDir -ArgumentList $frontendArgs -NoNewWindow -PassThru

    while (-not $backendProc.HasExited -and -not $frontendProc.HasExited) {
        Start-Sleep -Milliseconds 300
    }
    if ($backendProc.HasExited) {
        Write-Warning "Backend exited with code $($backendProc.ExitCode)."
    }
    if ($frontendProc.HasExited) {
        Write-Warning "Frontend exited with code $($frontendProc.ExitCode)."
    }
}
finally {
    if ($frontendProc -and -not $frontendProc.HasExited) {
        & taskkill /PID $frontendProc.Id /T /F 2>$null | Out-Null
    }
    if ($backendProc -and -not $backendProc.HasExited) {
        & taskkill /PID $backendProc.Id /T /F 2>$null | Out-Null
    }
    Write-Host "Caller-Agent services stopped." -ForegroundColor Cyan
}
