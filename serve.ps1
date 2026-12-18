# serve.ps1 - run the dashboard in production, unattended.
#
#   powershell -ExecutionPolicy Bypass -File .\serve.ps1
#
# One process serves both the dashboard and /api/v1 from one port, with the
# interactive API docs off. It runs in the FOREGROUND and never returns: that is
# deliberate, because whatever starts it - the Scheduled Task that
# install-service.ps1 registers, or a console for a quick check - is what owns
# its lifetime and restarts it if it dies.
#
# This is not host.ps1. host.ps1 is attended: it prints a link, waits, and takes
# the server down on Ctrl+C. This one is the thing you leave running.
#
#   -Port <n>      port to serve on (default 8001)
#   -Bind <addr>   0.0.0.0 to serve this network, 127.0.0.1 for this machine
#                  only (default 0.0.0.0)
#   -SkipBuild     reuse Frontend\dist instead of rebuilding
#
# The historian is read locally over Windows Authentication, read-only, exactly
# as in development. Nothing about the data path changes here.

param(
    [int]    $Port = 8001,
    [string] $Bind = "0.0.0.0",
    [switch] $SkipBuild
)

$ErrorActionPreference = "Stop"
$root     = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend  = Join-Path $root "Backend"
$frontend = Join-Path $root "Frontend"
$venvPy   = Join-Path $backend "venv\Scripts\python.exe"
$logDir   = Join-Path $root "logs"
$dist     = Join-Path $frontend "dist\index.html"

function Say($m) { Write-Output ("{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $m) }

# Fail, not throw. Under the Scheduled Task this script's output IS the record
# of what went wrong, read later by someone who was not here; a PowerShell stack
# trace wrapped around the one useful sentence buries it. The non-zero exit is
# what matters to the task, and exit gives that just as throw does.
function Fail($m) { Say ""; Say "FAILED: $m"; exit 1 }

Say "15 MW Meenakshi - starting in production mode"
Say "root $root"

# ── Prerequisites ─────────────────────────────────────────────────────────────
# Checked one at a time so the failure names the missing thing. Started by a
# Scheduled Task there is nobody watching, so each of these has to be legible
# later, in the log, by someone who was not here.
if (-not (Test-Path $venvPy)) { Fail "Backend\venv is missing. Run setup.ps1 first." }
if (-not (Test-Path (Join-Path $backend ".env"))) { Fail "Backend\.env is missing. Run setup.ps1 first." }
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory $logDir | Out-Null }

# ── Front-end build ───────────────────────────────────────────────────────────
# A production start must not depend on a build that someone remembered to run.
# It builds unless told not to, and refuses to start on a missing dist rather
# than serving the API alone - a dashboard that answers JSON at / looks to the
# client like the site is broken, which is worse than not starting.
if ($SkipBuild) {
    if (-not (Test-Path $dist)) { Fail "No Frontend\dist to reuse. Run without -SkipBuild." }
    Say "Reusing the existing front-end build."
} else {
    Say "Building the front-end..."
    Push-Location $frontend
    try {
        if (-not (Test-Path "node_modules")) { Fail "Frontend\node_modules is missing. Run setup.ps1 first." }
        # Not piped and not redirected: `2>&1` on a native command wraps each
        # stderr line in an ErrorRecord, which under ErrorActionPreference=Stop
        # aborts the script on npm's ordinary warnings. Its output goes to the
        # same stream this script is already writing to.
        npm run build
        if ($LASTEXITCODE -ne 0) { Fail "The front-end build failed." }
    } finally { Pop-Location }
    if (-not (Test-Path $dist)) { Fail "The build reported success but produced no dist\index.html." }
    Say "Front-end built."
}

# ── Port ──────────────────────────────────────────────────────────────────────
# Started at boot this is usually free, but a leftover process from a previous
# run holds it and uvicorn would exit with WinError 10048. Naming the owner is
# the difference between a one-line fix and an afternoon.
$held = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
if ($held) {
    $owner = Get-Process -Id $held[0].OwningProcess -ErrorAction SilentlyContinue
    Fail "Port $Port is already held by $($owner.ProcessName) (pid $($owner.Id)). Stop it, or use -Port."
}

# ── Production environment ────────────────────────────────────────────────────
# Set here rather than written into .env, so the same checkout can still be run
# in development by setup.ps1 and host.ps1 without editing a file back and
# forth. APP_ENV=production is what turns /docs, /redoc and /openapi.json off.
$env:APP_ENV        = "production"
$env:SERVE_FRONTEND = "true"
$env:LOG_DIR        = $logDir
if (-not $env:LOG_LEVEL) { $env:LOG_LEVEL = "INFO" }

Say "APP_ENV=production  SERVE_FRONTEND=true  LOG_DIR=$logDir"
Say "Serving on http://${Bind}:$Port"
if ($Bind -eq "0.0.0.0") {
    Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
        ForEach-Object { Say "  reachable on this network at http://$($_.IPAddress):$Port" }
}

# ── Run ───────────────────────────────────────────────────────────────────────
# In the foreground, with no --reload: a file watcher in production restarts the
# server on any stray write into the folder. Logging is the app's own, which
# rotates; this inherits stdout so a Scheduled Task's own capture works too.
#
# --no-access-log because the dashboard polls its KPIs every 8 seconds and its
# charts every 60. A line per request is roughly 40,000 a day from one open
# browser tab, which buries the startup errors and the stale-feed warnings that
# are the reason to read this log at all.
Set-Location $backend
& $venvPy -m uvicorn app.main:app --host $Bind --port $Port --no-access-log
$code = $LASTEXITCODE
Say "uvicorn exited with code $code"
exit $code
