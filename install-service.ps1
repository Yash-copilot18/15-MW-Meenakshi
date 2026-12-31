# install-service.ps1 - make the dashboard start on boot and stay up.
#
# Run this ONCE, in an ADMINISTRATOR PowerShell:
#
#   powershell -ExecutionPolicy Bypass -File .\install-service.ps1
#
# It registers a Scheduled Task that runs serve.ps1 at startup, restarts it if
# it crashes, and keeps it running after you log off. Windows restarts it on the
# next boot without anyone logging in at all.
#
#   -Port <n>        port to serve on (default 8001)
#   -Bind <addr>     0.0.0.0 for this network, 127.0.0.1 for this machine only
#   -User <domain\u> the account the task runs as (default: you)
#   -Status          show what is registered and whether it is running
#   -Uninstall       remove the task and stop the server
#
# ── Why a Scheduled Task and not a Windows service ───────────────────────────
# A real service needs a service-shaped executable; Python is not one, so the
# usual route is a third-party wrapper (NSSM, WinSW) downloaded onto a plant
# machine. A Scheduled Task with an at-startup trigger is built into Windows,
# needs nothing downloaded, and gives the same two things that matter: it starts
# without a user, and it restarts on failure.
#
# ── Why it cannot run as SYSTEM ───────────────────────────────────────────────
# The app reads the historian over Windows Authentication. On this installation
# the ACE15MW database has no database users of its own - access comes from
# being a SQL sysadmin, and the sysadmins are the plant accounts, not
# NT AUTHORITY\SYSTEM. SYSTEM has a server login, so it would connect and then
# be refused the database: the dashboard would start and every tile would be
# empty. So the task runs as a named account that can already read the
# historian. This script does NOT change anything in SQL Server.

param(
    [int]    $Port = 8001,
    [string] $Bind = "0.0.0.0",
    [string] $User = "$env:USERDOMAIN\$env:USERNAME",
    [switch] $BuildOnStart,
    [switch] $Status,
    [switch] $Uninstall
)

$ErrorActionPreference = "Stop"
$root     = Split-Path -Parent $MyInvocation.MyCommand.Path
$serve    = Join-Path $root "serve.ps1"
$taskName = "15 MW Meenakshi Dashboard"

function Say($m)  { Write-Output $m }
function Step($m) { Write-Output ""; Write-Output ("=" * 64); Write-Output $m; Write-Output ("=" * 64) }

function Test-Admin {
    ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# ── Status ────────────────────────────────────────────────────────────────────
if ($Status) {
    Step "Status"
    # The task and the port are reported separately and both always, because
    # they fail apart: the task can be registered and dead, or absent while
    # something else answers on the port. Reporting only the first would hide
    # a server nobody meant to leave running.
    $t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $t) {
        Say "Task          : not installed"
        Say "                (run this script with no arguments to install it)"
    } else {
        $info = Get-ScheduledTaskInfo -TaskName $taskName
        Say "Task          : $taskName"
        Say "State         : $($t.State)"
        Say "Runs as       : $($t.Principal.UserId)  (logon type $($t.Principal.LogonType))"
        Say "Last run      : $($info.LastRunTime)   result 0x$('{0:X}' -f $info.LastTaskResult)"
        Say "Next run      : $($info.NextRunTime)"
        Say "Action        : $($t.Actions[0].Execute) $($t.Actions[0].Arguments)"
    }

    $listen = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    if ($listen) {
        $p = Get-Process -Id $listen[0].OwningProcess -ErrorAction SilentlyContinue
        Say "Port $Port     : listening (pid $($p.Id), $($p.ProcessName))"
        try {
            $r = Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 5
            $kind = if ($r.Headers["Content-Type"] -match "text/html") { "dashboard" } else { "API only - NOT hosted mode" }
            Say "Health        : HTTP $($r.StatusCode), serving the $kind"
        } catch { Say "Health        : port is open but did not answer - $($_.Exception.Message)" }
    } else {
        Say "Port $Port     : nothing listening"
    }
    return
}

# ── Uninstall ─────────────────────────────────────────────────────────────────
if ($Uninstall) {
    Step "Removing"
    if (-not (Test-Admin)) { Say "Run this in an administrator PowerShell."; exit 1 }
    $t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $t) { Say "Not installed - nothing to remove." }
    else {
        Stop-ScheduledTask  -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Say "Scheduled Task removed."
    }

    # The task being gone does not stop a server it already started. But the
    # port is not proof of ownership: on a developer's machine 8001 is just as
    # likely to be their own `uvicorn --reload`, and killing that because
    # someone typed -Uninstall would be indefensible.
    #
    # Ownership is decided on the COMMAND LINE, not on the executable path.
    # Get-Process().Path on a venv interpreter reports the BASE interpreter it
    # was built from - C:\...\Python313\python.exe, not this project's
    # venv\Scripts\python.exe - so comparing paths never matches and this would
    # refuse to stop its own server every time. The command line does carry the
    # venv path and the module, so it identifies the process exactly.
    $listen = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    if ($listen) {
        $procId = $listen[0].OwningProcess
        $p      = Get-Process -Id $procId -ErrorAction SilentlyContinue
        $cmd    = (Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue).CommandLine
        $ours   = $cmd -and $cmd.Contains($root) -and $cmd -match "uvicorn\s+app\.main:app"
        if ($ours) {
            Stop-Process -Id $procId -Force
            Say "Stopped the server still holding port $Port (pid $procId)."
        } elseif ($p) {
            Say ""
            Say "Port $Port is held by $($p.ProcessName) (pid $procId), which is not"
            Say "this installation's server, so it was left running:"
            Say "  $cmd"
        }
    }
    Say ""
    Say "The reports already written are untouched, and nothing in the"
    Say "historian was changed by this at any point."
    return
}

# ── Install ───────────────────────────────────────────────────────────────────
Step "15 MW Meenakshi - install as a startup service"

if (-not (Test-Admin)) {
    Say "This needs an administrator PowerShell: registering a task that runs"
    Say "at startup, without a user logged on, is not something a normal"
    Say "session is allowed to do."
    Say ""
    Say "Right-click PowerShell, Run as administrator, then:"
    Say ""
    Say "  cd `"$root`""
    Say "  powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Port $Port"
    # exit, not throw: this is the expected way to run it the first time, and a
    # PowerShell stack trace on top of the instructions reads like a crash.
    exit 1
}

if (-not (Test-Path $serve)) { throw "serve.ps1 is missing from $root." }
if (-not (Test-Path (Join-Path $root "Backend\venv\Scripts\python.exe"))) { throw "Backend\venv is missing. Run setup.ps1 first." }
if (-not (Test-Path (Join-Path $root "Backend\.env")))                    { throw "Backend\.env is missing. Run setup.ps1 first." }

# The task REUSES the built front-end; it does not build one at boot.
#
# This used to register serve.ps1 with no -SkipBuild, which meant every start -
# including every unattended start at 3am after a power cut - ran `npm run
# build` first. That makes a plant's dashboard depend, at boot, on Node, on
# node_modules being intact, and on a build succeeding with nobody watching.
# Any one of those failing left the machine with no dashboard until someone
# noticed. A production start should do as little as possible, and a build is
# not part of serving.
#
# So the build happens once, here, before the task is registered - and if there
# is no dist, this refuses to install rather than registering a task that will
# fail at boot. Pass -BuildOnStart to go back to the old behaviour.
$dist = Join-Path $root "Frontend\dist\index.html"
if (-not $BuildOnStart -and -not (Test-Path $dist)) {
    throw ("Frontend\dist is missing, so there is nothing for the service to serve.`n" +
           "Build it once on a machine that has Node:  cd Frontend; npm run build`n" +
           "or copy a built dist in, then run this again.")
}
$serveArgs = if ($BuildOnStart) { "" } else { " -SkipBuild" }

Say "Folder   : $root"
Say "Runs as  : $User"
Say "Port     : $Port   bind $Bind"
Say ""
Say "That account must be able to read the historian over Windows"
Say "Authentication - it is the same login the dashboard uses today."

# Replace rather than fail, so re-running after a port change just works.
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Say ""
    Say "Already installed - replacing it."
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-ExecutionPolicy Bypass -NoProfile -NonInteractive -File `"$serve`" -Port $Port -Bind $Bind$serveArgs" `
    -WorkingDirectory $root

# At startup is the one that matters. At logon as well, so that a machine
# already running when this is installed picks it up at the next sign-in
# without waiting for a reboot.
$triggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    (New-ScheduledTaskTrigger -AtLogOn -User $User)
)

# S4U: runs whether or not the user is logged on, and needs no password stored
# anywhere - not in this script, not on disk. It has the account's local
# identity, which is what the local SQL Server instance authenticates.
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType S4U -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers `
    -Principal $principal -Settings $settings `
    -Description "Serves the 15 MW Meenakshi dashboard and API on port $Port. Reads the plant historian read-only." | Out-Null

Say ""
Say "Registered."

# ── Firewall ──────────────────────────────────────────────────────────────────
# Binding every interface is not enough on Windows: without an inbound rule the
# firewall drops the connection silently, which reads at the other end as "the
# site is down". On a domain machine this can be refused by Group Policy even
# when elevated - that is an IT request, not a fault here, so say so and carry
# on rather than failing the install.
if ($Bind -eq "0.0.0.0") {
    $ruleName = "15 MW Meenakshi dashboard ($Port)"
    if (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue) {
        Say "Firewall rule already present."
    } else {
        try {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound `
                -Protocol TCP -LocalPort $Port -Action Allow -Profile Private,Domain | Out-Null
            Say "Firewall opened for TCP $Port on private and domain networks."
        } catch {
            Say ""
            Say "Could not add the firewall rule: $($_.Exception.Message)"
            Say "If this machine's firewall is managed by Group Policy, ask IT to"
            Say "allow inbound TCP $Port on the domain profile. Until then the"
            Say "dashboard works on this machine but not from another one."
        }
    }
}

# ── Start and prove it ────────────────────────────────────────────────────────
Step "Starting"
Start-ScheduledTask -TaskName $taskName

$up = $false
foreach ($i in 1..60) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200 -and $r.Headers["Content-Type"] -match "text/html") { $up = $true; break }
    } catch { }
}

Step "Done"
if ($up) {
    Say "The dashboard is up and will come back on its own after a reboot."
    Say ""
    Say "    http://localhost:$Port"
    if ($Bind -eq "0.0.0.0") {
        Get-NetIPAddress -AddressFamily IPv4 |
            Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
            ForEach-Object { Say "    http://$($_.IPAddress):$Port   (from another machine on this network)" }
    }
} else {
    Say "The task was registered but the dashboard did not answer within a minute."
    Say "The first start builds the front-end, which can take longer on a cold"
    Say "machine. Check it with:"
    Say ""
    Say "  .\install-service.ps1 -Status -Port $Port"
    Say ""
    Say "and read the end of logs\meenakshi-api.log."
}
Say ""
Say "Manage it with:"
Say "  .\install-service.ps1 -Status -Port $Port"
Say "  .\install-service.ps1 -Uninstall -Port $Port"
Say "  Stop-ScheduledTask -TaskName '$taskName'"
