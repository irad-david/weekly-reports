# Keeps the weekly report app online at
#   your Worker's workers.dev address
#
# 1. starts the app server on 127.0.0.1:8000 if it is not running,
# 2. starts a free Cloudflare quick tunnel to it if the tunnel is down,
# 3. points the workers.dev Worker at the tunnel's new address.
# Safe to run any time: when everything is healthy it does nothing.
# A scheduled task runs it at sign-in and every 15 minutes (see register-task.ps1).

$ErrorActionPreference = "Stop"
$app = Split-Path $PSScriptRoot -Parent
$logs = Join-Path $app "instance\logs"
New-Item -ItemType Directory -Force $logs | Out-Null
$venvPython = Join-Path $app ".venv\Scripts\python.exe"
$python = if (Test-Path $venvPython) { $venvPython } else { (Get-Command python).Source }
$cloudflared = (Get-Command cloudflared).Source
$port = 8000

function Log($msg) { "$(Get-Date -Format s)  $msg" | Add-Content (Join-Path $logs "pilot.log") }

function Alive($pidFile) {
    if (-not (Test-Path $pidFile)) { return $false }
    return [bool](Get-Process -Id ([int](Get-Content $pidFile)) -ErrorAction SilentlyContinue)
}

function Responds($url) {
    try { return (Invoke-WebRequest "$url/login" -UseBasicParsing -TimeoutSec 20).StatusCode -eq 200 }
    catch { return $false }
}

# 1. App server ------------------------------------------------------------
$serverPid = Join-Path $logs "server.pid"
if (-not (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
    $env:WR_SECURE_COOKIES = "1"
    $p = Start-Process $python -ArgumentList "manage.py", "serve", "--host", "127.0.0.1", "--port", "$port" `
        -WorkingDirectory $app -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logs "server.log") `
        -RedirectStandardError (Join-Path $logs "server-error.log")
    $p.Id | Set-Content $serverPid
    Log "started app server (pid $($p.Id))"
    Start-Sleep -Seconds 4
}

# 2. Tunnel ----------------------------------------------------------------
$tunnelPid = Join-Path $logs "tunnel.pid"
$tunnelUrlFile = Join-Path $logs "tunnel.url"
$url = if (Test-Path $tunnelUrlFile) { (Get-Content $tunnelUrlFile).Trim() } else { "" }
$deployed = Join-Path $logs "worker.origin"
$workerOrigin = if (Test-Path $deployed) { (Get-Content $deployed).Trim() } else { "" }

if ((Alive $tunnelPid) -and $url -and (Responds $url) -and $workerOrigin -eq $url) {
    exit 0   # all healthy
}

if (-not ((Alive $tunnelPid) -and $url -and (Responds $url))) {
    if (Test-Path $tunnelPid) {
        Stop-Process -Id ([int](Get-Content $tunnelPid)) -Force -ErrorAction SilentlyContinue
    }
    $url = $null
    foreach ($attempt in 1..3) {
        $tunnelLog = Join-Path $logs "tunnel.log"
        Remove-Item $tunnelLog -ErrorAction SilentlyContinue
        $p = Start-Process $cloudflared -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$port" `
            -WindowStyle Hidden -PassThru `
            -RedirectStandardError $tunnelLog -RedirectStandardOutput (Join-Path $logs "tunnel-out.log")
        $p.Id | Set-Content $tunnelPid
        foreach ($i in 1..60) {
            Start-Sleep -Seconds 2
            # Skip api.trycloudflare.com, which appears in cloudflared's error messages.
            $m = Select-String -Path $tunnelLog -Pattern 'https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com' -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($m) { $url = $m.Matches[0].Value; break }
        }
        if ($url) {
            # Give the new hostname time to reach DNS; a lookup that comes too early is
            # cached by Windows as "not found" and every check after it fails.
            Start-Sleep -Seconds 10
            foreach ($i in 1..15) { if (Responds $url) { break }; Start-Sleep -Seconds 4 }
            break
        }
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        Log "tunnel attempt $attempt failed; retrying"
        Start-Sleep -Seconds 20
    }
    if (-not $url) { Log "could not open a tunnel (no internet?)"; exit 1 }
    $url | Set-Content $tunnelUrlFile
    Log "tunnel up at $url"
}

# 3. Point the Worker at the tunnel ----------------------------------------
Push-Location (Join-Path $PSScriptRoot "worker")
try {
    & npx --yes wrangler@4 deploy --var "ORIGIN:$url" *> (Join-Path $logs "worker-deploy.log")
    if ($LASTEXITCODE -ne 0) { Log "worker deploy failed (see worker-deploy.log)"; exit 1 }
} finally { Pop-Location }
$url | Set-Content $deployed
Log "workers.dev now forwards to $url"
