# Deploying the dashboard on a client machine

One Windows machine on the plant network serves the dashboard to everyone else.
No cloud account, no AWS, nothing to start by hand after a reboot.

The historian stays where it is. This machine reads it over the local network,
read-only, and serves a web page. Nothing is sent outside the site.

---

## 0. Before you travel

Confirm these with the client first. Each one is a trip back if it is wrong.

| Need | Why | How to check |
|---|---|---|
| Their SCADA logs into **SQL Server** | The dashboard reads SQL tables only. It speaks no SCADA protocol | Ask to see the historian database |
| A **read-only login** (`db_datareader`) | Reports only ever `SELECT` | Ask for user + password, or for your domain account to be granted |
| Table `DGR` and `ICR1_OG_MFM` exist | The reports name these | Step 4 confirms |
| Tags `<inverter>_TODAY_GENERATION` / `_TOTAL_GENERATION` | The integrator reads these | Step 4 confirms |
| A machine that stays on | It serves everyone else | — |
| Local admin on that machine, **once** | Steps 6 and 7 only | — |

**"We have live SCADA data" is not the same as "our SCADA writes to a SQL Server
historian."** Only the second one works here. Ask plainly.

### What the machine needs

- Windows 10/11 or Server
- **Python 3.13** on `PATH` (built against 3.13.17)
- **ODBC Driver 17 for SQL Server** (18 also works)
- A network route to their SQL Server — test with step 4
- Node.js **only if you build there**. Step 1 avoids it.

---

## 1. Copy the project

Copy the whole folder to the client machine, for example `C:\SolarDashboard`.

**Build the front-end here before you copy**, so the client machine needs no
Node at all:

```powershell
cd Frontend; npm run build
```

That produces `Frontend\dist`. Copy it with everything else. Leave out
`Backend\venv`, `Frontend\node_modules`, `Backend\.env` and `logs` — step 2
rebuilds the first, and `.env` must be written fresh for their site.

---

## 2. One-time setup

In a normal (non-admin) PowerShell, in the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

Creates `Backend\venv`, installs the pinned Python dependencies, and copies the
`.env` templates. It never overwrites an existing `.env`, so running it twice is
safe. It starts nothing.

---

## 3. Point it at their historian

```powershell
notepad Backend\.env
```

Set these four:

```
DB_SERVER=THEIRSERVER\SQLEXPRESS
DB_DATABASE=their_historian_db
DB_USER=
DB_PASSWORD=
```

**Leave `DB_USER` and `DB_PASSWORD` empty** if your Windows account has been
granted read access — it then connects as the account the service runs as, and
no credential is stored anywhere.

**Fill both in** if they issued a SQL login. Paste the password exactly as
given, without adding quotes; a password containing `;` `{` `}` `=` or a space
is brace-quoted for ODBC automatically. Setting only one of the two is refused
at startup, naming the missing half.

Also set the nameplate capacity if this plant is not 15 MW:

```
INSTALLED_CAPACITY_MW=15
```

`.env` is git-ignored at both levels and no `.env` is tracked, so a credential
put here will not reach the repository. It is still plain text on disk.

---

## 4. Verify before going further — do not skip this

```powershell
cd Backend; .\venv\Scripts\python.exe tools\preflight_live.py
```

Read-only: every statement is a `SELECT`, most with `(NOLOCK)`. It writes
nothing and changes no setting. It checks five things:

1. **Connection** — proves the route, the driver and the login all work
2. **Tables** — `DGR` and the meter table exist
3. **Tags** — all eight generation columns plus `LocalCol`
4. **Freshness** — how old the newest row is. On a live feed this should say
   *"the feed is live"*; minutes or days means the logger is stalled
5. **Units** — the inverter sum against the export meter on three real days

**Section 5 is the one that can go wrong silently.** Matching column names do
not guarantee matching scaling: the code treats inverter counters as MWh and
divides the export meter by 1000. The ratio should land near **1.01** — that is
ordinary transformer and line loss. A ratio near 1000 or 0.001 means this site
scales these tags differently, and **no figure can be trusted until that is
resolved**. Stop and send the output back rather than carrying on.

It ends with `READY` or `NOT READY` and a non-zero exit code. Only continue on
`READY`.

---

## 5. Try it in the foreground

```powershell
powershell -ExecutionPolicy Bypass -File .\serve.ps1 -Port 8011 -SkipBuild
```

One process serves the dashboard and `/api/v1` from one port, so there is no
second server and no CORS. It prints the addresses it is reachable on, then
runs in the foreground and does not return — that is deliberate.

Open `http://localhost:8011` on that machine. Check the dashboard loads, the
tiles have numbers, and the charts draw. `Ctrl+C` to stop.

`-SkipBuild` reuses the `dist` you copied in step 1. Drop it only if Node is
installed there and you want a fresh build.

---

## 6. Make it start on boot — **Administrator PowerShell**

```powershell
powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Port 8011
```

Registers a Scheduled Task that runs `serve.ps1` at startup, restarts it if it
crashes, and keeps it running after logoff. Windows starts it on the next boot
with nobody logged in.

A Scheduled Task rather than a true Windows service: Python is not a
service-shaped executable, so a real service needs a third-party wrapper (NSSM,
WinSW) downloaded onto a plant machine. The task is built into Windows and gives
the two things that matter — starts without a user, restarts on failure.

**Which account it runs as.** It defaults to yours. With Windows Authentication
it *must* be an account that can already read the historian — `SYSTEM` gets a
server login but is then refused the database, and the dashboard comes up with
every tile empty. If they issued a SQL login (step 3), that constraint is gone
and any account will do:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Port 8011 -User "DOMAIN\service_account"
```

Confirm it took:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Status
```

---

## 7. Open the port — **Administrator PowerShell**

```powershell
New-NetFirewallRule -DisplayName "Solar Dashboard 8011" -Direction Inbound -Protocol TCP -LocalPort 8011 -RemoteAddress LocalSubnet -Profile Domain -Action Allow
```

`-RemoteAddress LocalSubnet` keeps it to the plant network. Do not widen it to
`Any`.

If their Group Policy sets `DefaultInboundAction = Block`, that can stay as it
is, **provided** policy also allows local rules. Check:

```powershell
Get-NetFirewallProfile -PolicyStore ActiveStore | Select-Object Name,DefaultInboundAction,AllowLocalFirewallRules
```

`AllowLocalFirewallRules = True` means the rule above merges with policy and
survives refresh. If it is `False`, their IT must add the rule to Group Policy
instead — nothing you can do on the machine will work.

---

## 8. Ask for a fixed address

```powershell
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.PrefixOrigin -eq "Dhcp" }
```

If the machine is on DHCP, **ask their IT for a reservation or a static
address.** This is not optional housekeeping: a lease moved on our own test
machine overnight, between one working day and the next, and every bookmark
would have broken. Give colleagues the **hostname**, not the IP.

---

## 9. Verify from somebody else's PC

The only test that counts. From another machine on the plant network:

```powershell
Test-NetConnection -ComputerName THEIR-MACHINE-NAME -Port 8011
```

`TcpTestSucceeded : True`, then open `http://THEIR-MACHINE-NAME:8011` in a
browser.

A test from the serving machine to its own address proves the app works but
**not** that the firewall allows anyone in — that traffic does not cross the
inbound filter the same way. Test from a different PC.

---

## 10. Day to day

```powershell
powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Status
```

```powershell
Get-Content logs\*.log -Tail 50
```

Logs rotate and are capped at `(LOG_BACKUPS + 1) x LOG_MAX_MB` — 25 MB at the
defaults, so it is safe to leave running for months. Access logging is off on
purpose: one open browser tab polls KPIs every 8 seconds, which would be about
40,000 lines a day and would bury the startup errors and stale-feed warnings
that are the reason to read the log.

Restart after changing `.env`:

```powershell
Restart-ScheduledTask -TaskName "15 MW Meenakshi Dashboard"
```

To deploy a new version: copy the new files over, rebuild `dist` (or copy a
fresh one), then restart the task as above.

---

## 11. Rollback

```powershell
powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Uninstall
```

Removes the task and stops the server. Then remove the firewall rule:

```powershell
Remove-NetFirewallRule -DisplayName "Solar Dashboard 8011"
```

Nothing else is left behind. The dashboard never writes to the historian, so
there is nothing to undo in their database.

---

## 12. When something is wrong

| Symptom | Cause | Fix |
|---|---|---|
| `preflight` fails at step 1 | No route, wrong server name, or bad login | Check `DB_SERVER`, and that port 1433 is reachable |
| `Data source name not found` | ODBC driver missing | Install ODBC Driver 17 |
| `DB_PASSWORD is empty` | Only one of user/password set | Set both, or clear both |
| `preflight` says table not found | Different schema at this site | Send the output back — `site.py` names the tables |
| Units ratio near 1000 or 0.001 | Tags scaled differently | **Stop.** Send the output back |
| Dashboard loads, tiles empty | Service account cannot read the database | Reinstall with `-User`, or use a SQL login |
| `Port 8011 is already held` | Something else has it | `-Port` another, or stop the holder |
| Works locally, not from other PCs | Firewall rule missing or policy blocks local rules | Step 7 |
| Worked yesterday, not today | DHCP lease moved | Step 8 |
| Banner: "No new plant data for N days" | The historian has stopped logging | Their problem, not the dashboard's — it is reporting honestly |

---

## What has and has not been tested

Verified on the development machine: `serve.ps1`'s behaviour (done by hand on
port 8011 — bundle served, all API calls `200`, no console errors, listening on
`0.0.0.0`), `preflight_live.py` against the real historian, the credential path
including awkward passwords and the half-configured guard, and that Windows
Authentication still connects unchanged.

**Not tested:** `install-service.ps1` itself, because it requires local admin and
the development account does not have it. Its logic reads correctly and it
reports its own state with `-Status`, but step 6 is the one step being run for
the first time at the client. Run step 5 first so you know the server works
before the task is registered, and `-Status` straight after.
