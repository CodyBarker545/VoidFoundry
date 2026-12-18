param([switch]$Production)
# One-command start: preflight, migrate, start the servers, stop exactly those on Ctrl+C.
# -Production builds the frontend once and lets the backend serve it (one process, port 8000).
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $root
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'No .venv found. See README Setup.' }

$doctorArgs = @('-m', 'backend.app.doctor')
if ($Production) { $doctorArgs += '--production' }
& $python @doctorArgs
if ($LASTEXITCODE) { throw 'Preflight failed. Apply the fixes above and run again.' }

& $python -m alembic upgrade head
if ($LASTEXITCODE) { throw 'Migration failed' }

if ($Production) {
    npm run build --prefix frontend
    if ($LASTEXITCODE) { throw 'Frontend build failed' }
    $env:VF_SERVE_FRONTEND = '1'
}

$logs = Join-Path $root 'var\logs'
New-Item -ItemType Directory -Force $logs | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$started = @()

function Start-Child($name, $file, $arguments) {
    $log = Join-Path $logs "$name-$stamp.log"
    $p = Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $root -NoNewWindow -PassThru `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    Write-Host "$name started (process $($p.Id)); log $log"
    return $p
}

try {
    $started += Start-Child 'backend' $python '-m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000'
    if ($Production) {
        Write-Host 'Open http://127.0.0.1:8000'
    } else {
        $npm = (Get-Command npm.cmd).Source
        $started += Start-Child 'frontend' $npm 'run dev --prefix frontend'
        Write-Host 'Open http://127.0.0.1:5173'
    }
    Write-Host 'Press Ctrl+C to stop.'
    while ($true) {
        foreach ($p in $started) { if ($p.HasExited) { throw "A server stopped (process $($p.Id)); see var\logs." } }
        Start-Sleep -Seconds 2
    }
} finally {
    # Only the processes started above, with their children.
    foreach ($p in $started) {
        if (-not $p.HasExited) { & taskkill.exe /PID $p.Id /T /F | Out-Null }
    }
}
