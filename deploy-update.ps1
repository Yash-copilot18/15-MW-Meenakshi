# deploy-update.ps1 - update an INSTALLED 15 MW Meenakshi dashboard in place.
#
# Run this on the PLANT machine, from inside the extracted update bundle:
#
#   powershell -ExecutionPolicy Bypass -File .\deploy-update.ps1 -Target "D:\MEENAKSHI_15MW\15-MW-Meenakshi" -Port 8011
#
# This is an UPDATE, not an install. setup.ps1 and install-offline.ps1 build a
# machine from nothing; this one assumes that has already happened and replaces
# the code on top of it.
#
# WHAT IT NEVER TOUCHES, because these are the plant's and not ours:
#
#   Backend\.env          the historian login
#   Backend\venv          the Python environment
#   logs\                 the service's own record
#   reports\              reports already written
#
# Everything it does replace is backed up first, and if the new build fails its
# health check the previous one is put back and restarted before this exits.
# A failed update should leave a working dashboard, not a dark screen.
#
#   -Target <path>   the installed copy to update (required)
#   -Port <n>        the port it serves on (default 8011)
#   -NoService       replace the files but leave the Scheduled Task alone
#   -KeepBackups <n> how many previous versions to retain (default 5)

param(
    [Parameter(Mandatory = $true)]
    [string] $Target,
    [int]    $Port = 8011,
    [switch] $NoService,
    [int]    $KeepBackups = 5
)

$ErrorActionPreference = "Stop"
$src      = Split-Path -Parent $MyInvocation.MyCommand.Path
# MUST match $taskName in install-service.ps1 exactly. If these drift, this
# script stops nothing, starts nothing, and then "rolls back" a perfectly
# good update because the server it never started did not answer.
$taskName = "15 MW Meenakshi Dashboard"
$stamp    = Get-Date -Format "yyyy-MM-dd_HHmmss"

function Say($m)  { Write-Output ("{0}  {1}" -f (Get-Date -Format "HH:mm:ss"), $m) }
function Step($m) { Write-Output ""; Say "== $m" }
function Fail($m) { Write-Output ""; Say "FAILED: $m"; exit 1 }

Say "15 MW Meenakshi - update"
Say "from $src"
Say "to   $Target"

# ── Check both ends before changing anything ─────────────────────────────────
# Every one of these is cheap, and each names exactly what is wrong. Finding out
# halfway through a copy that the target was the wrong folder is not recoverable
# in the same way.
Step "Checking the bundle and the installation"
foreach ($p in @("Backend\app\main.py", "Frontend\dist\index.html", "serve.ps1", "install-service.ps1")) {
    if (-not (Test-Path (Join-Path $src $p))) { Fail "This bundle is incomplete - $p is missing." }
}
if (-not (Test-Path $Target)) { Fail "There is no installation at $Target." }
foreach ($p in @("Backend\.env", "Backend\venv\Scripts\python.exe")) {
    if (-not (Test-Path (Join-Path $Target $p))) {
        Fail "$Target is not a working installation - $p is missing. Use setup.ps1 for a first install."
    }
}
if ((Resolve-Path $src).Path -eq (Resolve-Path $Target).Path) { Fail "The bundle and the target are the same folder." }
Say "Both ends look right."

$venvPy = Join-Path $Target "Backend\venv\Scripts\python.exe"

# ── Stop the running server ──────────────────────────────────────────────────
# The task first, then whatever still holds the port: stopping the task kills
# the PowerShell that launched uvicorn, and the python process beneath it can
# outlive its parent and keep the port. A file copy over a running server is
# how you get a half-updated installation.
Step "Stopping the service"
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Say "Scheduled Task stopped."
} else {
    Say "No Scheduled Task registered (that is fine if it was started by hand)."
}

for ($i = 0; $i -lt 15; $i++) {
    $held = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    if (-not $held) { break }
    $procId = $held[0].OwningProcess
    $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue).CommandLine
    # Only ever stop OUR server. Ownership is decided on the command line, not
    # the executable path: a venv interpreter reports the base Python it was
    # built from, so a path comparison never matches.
    if ($cmd -and $cmd -match "uvicorn\s+app\.main:app") {
        Say "Stopping the server on port $Port (pid $procId)."
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    } else {
        Fail "Port $Port is held by something that is not this dashboard (pid $procId): $cmd"
    }
}
if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) {
    Fail "Port $Port is still held after 15 attempts."
}
Say "Port $Port is free."

# ── Back up what we are about to replace ─────────────────────────────────────
Step "Backing up the current version"
$backupRoot = Join-Path $Target "backups"
$backup     = Join-Path $backupRoot $stamp
New-Item -ItemType Directory -Path $backup -Force | Out-Null
foreach ($rel in @("Backend\app", "Frontend\dist")) {
    $from = Join-Path $Target $rel
    if (Test-Path $from) {
        $to = Join-Path $backup $rel
        New-Item -ItemType Directory -Path $to -Force | Out-Null
        robocopy $from $to /E /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { Fail "Could not back up $rel (robocopy $LASTEXITCODE)." }
    }
}
Get-ChildItem (Join-Path $Target "*.ps1") -ErrorAction SilentlyContinue |
    Copy-Item -Destination $backup -Force
Say "Saved to $backup"

# Keep the last few and no more: these are whole copies of the app, and an
# unbounded pile of them fills the plant's disk silently.
Get-ChildItem $backupRoot -Directory -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | Select-Object -Skip $KeepBackups |
    ForEach-Object { Say "Removing old backup $($_.Name)"; Remove-Item $_.FullName -Recurse -Force }

# ── Copy the new version in ──────────────────────────────────────────────────
# /MIR on app and dist, so a file deleted upstream goes here too - a stale
# module left behind is the kind of thing that works until it doesn't. Nothing
# mirrors the target ROOT, which is what protects venv, .env, logs and reports.
Step "Installing the new version"
foreach ($rel in @("Backend\app", "Frontend\dist")) {
    $from = Join-Path $src $rel
    $to   = Join-Path $Target $rel
    robocopy $from $to /MIR /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "Could not copy $rel (robocopy $LASTEXITCODE)." }
    Say "$rel updated."
}
foreach ($rel in @("Backend\tests", "docs")) {
    $from = Join-Path $src $rel
    if (Test-Path $from) {
        robocopy $from (Join-Path $Target $rel) /MIR /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
        if ($LASTEXITCODE -lt 8) { Say "$rel updated." }
    }
}
Get-ChildItem (Join-Path $src "*.ps1") | Copy-Item -Destination $Target -Force
Copy-Item (Join-Path $src "Backend\requirements.txt")  (Join-Path $Target "Backend\") -Force -ErrorAction SilentlyContinue
Copy-Item (Join-Path $src "Backend\.env.example")      (Join-Path $Target "Backend\") -Force -ErrorAction SilentlyContinue
Say "Scripts updated."

# The plant's own settings are confirmed present, not assumed: this is the one
# file whose loss would be silent until the next restart failed.
if (-not (Test-Path (Join-Path $Target "Backend\.env"))) { Fail "Backend\.env is gone. Restore it from $backup before starting." }
Say "Backend\.env is untouched."

# ── Re-register the service ──────────────────────────────────────────────────
Step "Registering the service"
if ($NoService) {
    Say "Skipped (-NoService)."
} else {
    & powershell -ExecutionPolicy Bypass -NoProfile -File (Join-Path $Target "install-service.ps1") -Port $Port
    if ($LASTEXITCODE -ne 0) { Fail "install-service.ps1 exited with $LASTEXITCODE. The old version is in $backup." }
}

# ── Start it and prove it works ──────────────────────────────────────────────
Step "Starting and checking"
Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue

$base = "http://127.0.0.1:$Port"
$ok = $false
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 3
    try {
        $h = Invoke-RestMethod "$base/health" -TimeoutSec 5
        if ($h.status -eq "ok") { $ok = $true; break }
    } catch { }
}
if (-not $ok) {
    Say "The new version did not answer /health within two minutes. Rolling back."
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    foreach ($rel in @("Backend\app", "Frontend\dist")) {
        $from = Join-Path $backup $rel
        if (Test-Path $from) { robocopy $from (Join-Path $Target $rel) /MIR /NFL /NDL /NJH /NJS /NP | Out-Null }
    }
    Get-ChildItem (Join-Path $backup "*.ps1") -ErrorAction SilentlyContinue | Copy-Item -Destination $Target -Force
    Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Fail "Rolled back to the previous version and restarted it. Read logs\ for why the new one would not start."
}
Say "/health answered ok."

# Health only proves the process is up. This proves it can still read the
# historian, which is the failure that matters and the one a restart hides.
try {
    $k = Invoke-RestMethod "$base/api/v1/dashboard/kpis" -TimeoutSec 20
    Say ("Historian read ok - today {0} MWh, {1} MW now, {2} inverters running." -f `
         $k.today_energy.value, $k.current_power.value, $k.inverters_running.value)

    # Whether the FEED is moving is a different question from whether the
    # server is up, and it is the one that actually goes wrong at a plant. A
    # dashboard serving yesterday's numbers looks perfectly healthy.
    if ($k.freshness.live) {
        Say ("Feed is live - last reading {0}." -f $k.freshness.as_of_display)
    } else {
        $age = [int]($k.freshness.age_seconds / 3600)
        Say ""
        Say ("WARNING: the feed is NOT live. Last plant reading {0} ({1} h ago)." -f `
             $k.freshness.as_of_display, $age)
        Say "The dashboard is working; it is the historian that has stopped"
        Say "writing. That is a plant-side issue, not an issue with this update."
    }
} catch {
    Say ""
    Say "WARNING: the dashboard is serving, but the historian could not be read:"
    Say "  $($_.Exception.Message)"
    Say "Check DB_SERVER / DB_NAME / DB_USER in Backend\.env, and that the"
    Say "account this service runs as can still read the historian."
}

Step "Done"
Say "Serving on port $Port."
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
    ForEach-Object { Say "  http://$($_.IPAddress):$Port" }
Say "Previous version kept at $backup"
