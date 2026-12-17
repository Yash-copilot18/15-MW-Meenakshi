# host.ps1 - publish this dashboard on one URL.
#
#   powershell -ExecutionPolicy Bypass -File .\host.ps1
#
# Builds the front-end, starts the API with SERVE_FRONTEND=true so that one
# process serves BOTH the dashboard and /api/v1, then opens a Cloudflare Tunnel
# to it and prints the public link.
#
# The tunnel dials out to Cloudflare, so this needs no port forwarding, no
# inbound firewall rule and no static IP. It reads the historian locally over
# Windows Authentication exactly as before - nothing about the data path or the
# read-only access changes.
#
# The link lives only while this machine is awake and this script is running.
# Press Ctrl+C to take it down.
#
#   -Port <n>    the local port to serve on (default 8001)
#   -SkipBuild   reuse Frontend\dist instead of rebuilding
#   -Lan         serve to this network instead of opening a tunnel
#
# -Lan is the one to use when the reader is on the same network. It binds every
# interface rather than loopback and prints this machine's address, so there is
# nothing published to the internet, no account and no tunnel - and so nothing
# for a network policy to refuse.

param(
    [int]    $Port = 8001,
    [switch] $SkipBuild,
    [switch] $Lan
)

# Loopback alone is unreachable from another machine, which is the whole point
# of -Lan. Without it, nothing but the tunnel can see the server.
$bindHost = if ($Lan) { "0.0.0.0" } else { "127.0.0.1" }

$ErrorActionPreference = "Stop"
$root     = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend  = Join-Path $root "Backend"
$frontend = Join-Path $root "Frontend"
$venvPy   = Join-Path $backend "venv\Scripts\python.exe"
$logDir   = Join-Path $root "logs"

function Step($t) { Write-Output ""; Write-Output ("=" * 64); Write-Output $t; Write-Output ("=" * 64) }

if (-not (Test-Path $logDir)) { New-Item -ItemType Directory $logDir | Out-Null }

Step "Checks"
if (-not (Test-Path $venvPy)) { throw "Backend\venv is missing. Run setup.ps1 first." }
& $venvPy -V
if (-not (Test-Path (Join-Path $backend ".env"))) { throw "Backend\.env is missing. Run setup.ps1 first." }

$cf = $null
if (-not $Lan) { $cf = Get-Command cloudflared -ErrorAction SilentlyContinue }
if (-not $Lan -and -not $cf) {
    Write-Output ""
    Write-Output "cloudflared is not installed - it is what makes the link public."
    Write-Output "Install it, then run this script again:"
    Write-Output ""
    Write-Output "  winget install --id Cloudflare.cloudflared -e"
    Write-Output ""
    Write-Output "or download cloudflared-windows-amd64.exe from"
    Write-Output "  https://github.com/cloudflare/cloudflared/releases/latest"
    Write-Output "rename it to cloudflared.exe and put it in a folder on PATH."
    throw "cloudflared not found."
}

# A port already in use is the whole failure mode here: uvicorn exits with
# WinError 10048, and a health check against that port then answers happily from
# whatever was already there - which serves no front-end, so the tunnel would
# publish a JSON stub of a dashboard.
$held = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
if ($held) {
    $owner = (Get-Process -Id $held[0].OwningProcess -ErrorAction SilentlyContinue)
    Write-Output ""
    Write-Output "Port $Port is already in use by $($owner.ProcessName) (pid $($owner.Id))."
    Write-Output "That is probably the development backend. Either stop it, or pick"
    Write-Output "another port:"
    Write-Output ""
    Write-Output "  .\host.ps1 -Port 8011"
    throw "Port $Port is in use."
}

Step "Building the front-end"
if ($SkipBuild) {
    if (-not (Test-Path (Join-Path $frontend "dist\index.html"))) { throw "No existing build to reuse. Drop -SkipBuild." }
    Write-Output "Reusing the existing Frontend\dist."
} else {
    Push-Location $frontend
    try {
        if (-not (Test-Path "node_modules")) { throw "Frontend\node_modules is missing. Run setup.ps1 first." }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "The front-end build failed." }
    } finally { Pop-Location }
}

Step "Starting the API"
# SERVE_FRONTEND makes this process serve Frontend\dist as well, so the tunnel
# has a single port to publish.
$env:SERVE_FRONTEND = "true"
$api = Start-Process -FilePath $venvPy `
    -ArgumentList "-m","uvicorn","app.main:app","--host",$bindHost,"--port","$Port" `
    -WorkingDirectory $backend `
    -RedirectStandardOutput (Join-Path $logDir "api.log") `
    -RedirectStandardError  (Join-Path $logDir "api.err.log") `
    -PassThru
Write-Output "uvicorn pid $($api.Id), logging to logs\api.log"

# Two things have to be true, and the obvious check establishes neither on its
# own: that the process WE started is alive, and that the thing answering is in
# hosted mode. Hosted mode serves index.html at / - development serves JSON - so
# the content type is what tells the two apart.
$up = $false
foreach ($i in 1..30) {
    Start-Sleep -Milliseconds 700
    if ($api.HasExited) { break }
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200 -and $r.Headers["Content-Type"] -match "text/html") { $up = $true; break }
    } catch { }
}
if (-not $up) {
    Write-Output "The API did not come up. Last lines of logs\api.err.log:"
    Get-Content (Join-Path $logDir "api.err.log") -Tail 20 -ErrorAction SilentlyContinue
    Stop-Process -Id $api.Id -Force -ErrorAction SilentlyContinue
    throw "API failed to start."
}
Write-Output "API healthy on http://127.0.0.1:$Port"

if ($Lan) {
    Step "Opening the port to this network"

    # Binding every interface is not enough on Windows: the firewall still drops
    # the connection, and it does so silently, which reads to the person at the
    # other end as "the site is down".
    $ruleName = "15 MW Meenakshi dashboard ($Port)"
    $rule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($rule) {
        Write-Output "Firewall rule already present."
    } else {
        $admin = ([Security.Principal.WindowsPrincipal] `
                  [Security.Principal.WindowsIdentity]::GetCurrent()
                 ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        if ($admin) {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound `
                -Protocol TCP -LocalPort $Port -Action Allow `
                -Profile Private,Domain | Out-Null
            Write-Output "Added a firewall rule for port $Port (private and domain networks)."
        } else {
            Write-Output "No firewall rule for port $Port, and this window is not elevated."
            Write-Output "If the other machine cannot reach the dashboard, run this once"
            Write-Output "in an administrator PowerShell:"
            Write-Output ""
            Write-Output "  New-NetFirewallRule -DisplayName '$ruleName' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private,Domain"
        }
    }

    $addrs = Get-NetIPAddress -AddressFamily IPv4 |
             Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
             Select-Object -ExpandProperty IPAddress

    Step "Done"
    Write-Output "The dashboard is live on this network at:"
    Write-Output ""
    foreach ($a in $addrs) { Write-Output "    http://${a}:$Port" }
    Write-Output ""
    Write-Output "Anyone on this network can open that. Nothing is published to the"
    Write-Output "internet. The address lasts as long as this machine keeps it, and"
    Write-Output "the dashboard lasts as long as this window stays open."
    Write-Output ""
    Write-Output "Press Ctrl+C to take it down."

    try {
        while ($true) {
            Start-Sleep -Seconds 5
            if ($api.HasExited) { Write-Output "The API stopped. See logs\api.err.log."; break }
        }
    } finally {
        Write-Output "Stopping..."
        Stop-Process -Id $api.Id -Force -ErrorAction SilentlyContinue
        Write-Output "Stopped."
    }
    return
}

Step "Opening the tunnel"
$tunLog = Join-Path $logDir "tunnel.log"
if (Test-Path $tunLog) { Remove-Item $tunLog -Force }
$tun = Start-Process -FilePath $cf.Source `
    -ArgumentList "tunnel","--no-autoupdate","--url","http://127.0.0.1:$Port" `
    -RedirectStandardOutput $tunLog `
    -RedirectStandardError  (Join-Path $logDir "tunnel.err.log") `
    -PassThru
Write-Output "cloudflared pid $($tun.Id)"

# cloudflared prints the hostname it was given once the edge accepts it.
# A quick tunnel can take the better part of a minute to be given a hostname,
# and 28 seconds was not enough: the first run died here with the request still
# in flight.
$url = $null
foreach ($i in 1..120) {
    Start-Sleep -Milliseconds 700
    $hit = Select-String -Path $tunLog,(Join-Path $logDir "tunnel.err.log") `
                         -Pattern "https://[-a-z0-9]+\.trycloudflare\.com" `
                         -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { $url = $hit.Matches[0].Value; break }
}

Step "Done"
if ($url) {
    Write-Output "The dashboard is live at:"
    Write-Output ""
    Write-Output "    $url"
    Write-Output ""
    Write-Output "Send that to the client. They need nothing installed."
} else {
    Write-Output "The tunnel started but did not report a URL. See logs\tunnel.log."
}
Write-Output ""
Write-Output "ANYONE WITH THE LINK CAN SEE THE PLANT. It carries no password."
Write-Output "The address changes every time this script runs, and the link dies"
Write-Output "when this window closes or this machine sleeps."
Write-Output ""
Write-Output "Press Ctrl+C to take it down."

try {
    while ($true) {
        Start-Sleep -Seconds 5
        if ($api.HasExited) { Write-Output "The API stopped. See logs\api.err.log."; break }
        if ($tun.HasExited) { Write-Output "The tunnel stopped. See logs\tunnel.log."; break }
    }
} finally {
    Write-Output "Stopping..."
    Stop-Process -Id $tun.Id -Force -ErrorAction SilentlyContinue
    Stop-Process -Id $api.Id -Force -ErrorAction SilentlyContinue
    Write-Output "Stopped."
}
