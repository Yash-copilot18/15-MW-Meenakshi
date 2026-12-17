# 15 MW Meenakshi — Solar Monitoring

Monitoring and reporting for the 15 MW solar plant at Sivagangai District,
Tamil Nadu. Same interface as the other Trinity Touch plant installations; the
data layer is this plant's own, because the topology is different.

---

## What the plant looks like to this application

Read from the `ACE15MW` historian — 89 tables, discovered at startup rather
than listed in code:

| Equipment type | Count | Example table |
|---|---|---|
| Inverter | 4 | `ICR1_INVERTER1` |
| String Combiner | 60 | `ICR1_INVERTER1_SMB1` |
| Energy Meter (MFM) | 7 | `ICR1_OG_MFM` |
| Breaker (VCB) | 4 | `ICR1_IC1_VCB` |
| Protection Relay | 4 | `ICR1_IC1_RELAY` |
| Annunciator | 4 | `ICR1_IC1_ANNUNCIATOR` |
| Transformer (IDT) | 2 | `ICR1_IDT` |
| Weather Station | 1 | `WMS` |

Two inverter control rooms with two inverters each. ICR1 carries 17 combiner
boxes per inverter, ICR2 carries 13. ICR2 feeds through ICR1's outgoing
feeder, so **`ICR1_OG_MFM` is the whole plant's export meter**.

**There is no plant controller table.** Plant power comes from
`DASHBORAD_TREND."ACTIVE POWER"` (kW, one sample a minute) and plant energy
from the outgoing meter. That is the main structural difference from a site
that exports a PPC block, and the reason `app/routers/dashboard.py` is written
for this plant rather than shared.

### Units are not uniform — this matters

| Column family | Unit |
|---|---|
| `TODAY_*` energy (`TODAY_EXPORT_ENERGY`, `TODAY_GENERATION`) | **kWh** |
| `TOTAL_*` energy (`TOTAL_EXPORT_ENERGY`, `TOTAL_GENERATION`) | **MWh** |
| `ACTIVE POWER`, `AC_POWER`, `DC_POWER` | kW |

Established from the data, not assumed: on 2026-12-01 the outgoing meter read
`TODAY_EXPORT_ENERGY` 28,666 while `TOTAL_EXPORT_ENERGY` rose by exactly
28.666 over the same day, and the same relationship holds on every day in the
archive.

### The meter reports impossible days

Six days carry a spike — 2,154,172 kWh on 2026-10-27, against a plant that
cannot export more than 15 MW × 24 h. Samples above nameplate × 24 h (+10%
headroom) are rejected before anything is summed; see
`site.DAILY_ENERGY_CEILING_KWH`. On every day where the archive is complete,
the surviving meter reading and an independent integral of the power channel
agree to within 0.25 MWh. Without the guard, "yearly energy" read 16,281 MWh
against a lifetime meter of 4,989 MWh.

### Performance ratio reads above 100%

`INSTALLED_CAPACITY_MW` is the 15 MW **AC** rating, and referencing energy to
AC capacity when the array is oversized gives roughly 113%. The figure is not
clamped, because a clamp would hide it. Set `INSTALLED_CAPACITY_MW` to the DC
nameplate (kWp) once it is known and the ratio lands where it should.

### Alarms

This database has no alarm log. The dashboard's alarm panel reads the boolean
trip flags on the annunciators, relays and breakers instead, so it shows
conditions **standing now** rather than a history. Healthy-state flags (CB in
service, spring charged, remote position) are never reported as alarms.

---

## Getting a copy on a new machine

Install these first. The versions on the right are the ones this application
has been run and verified on; the setup script checks for each and stops with
a plain message if one is missing.

| Needed | Verified on | Notes |
|---|---|---|
| Git | 2.56 | to clone, and to take later updates |
| Python | 3.13 | must be on `PATH` — tick "Add python.exe to PATH" in the installer |
| Node.js | 18 or newer (26.14 here) | ships `npm` |
| ODBC Driver 17 for SQL Server | — | how Python reaches SQL Server; the driver is separate from SQL Server itself |
| SQL Server holding `ACE15MW` | — | reachable from this machine, with the Windows account that will run the app able to read it |

Then clone it:

```powershell
git clone https://github.com/Yash-copilot18/15-MW-Meenakshi.git
cd 15-MW-Meenakshi
```

Git does not carry everything the application needs to run — `Backend\venv`,
`Frontend\node_modules` and both `.env` files are deliberately left out, the
first two because they are machine-specific and the `.env` files because they
would put a plant's database server in a public repository. The setup script
below creates all four, which is why a fresh clone is not yet runnable.

To take later changes, from inside the folder:

```powershell
git pull
```

A pull that touches `Backend/requirements.txt` or `Frontend/package.json`
needs the setup script run again; it reuses what is already there and leaves
both `.env` files untouched.

## Setting it up

Once per machine:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

That creates `Backend\venv`, installs the pinned Python and Node packages,
copies both `.env` templates if they are missing, lists the SQL Server ODBC
drivers it can see, and finishes by connecting to the database and printing
the server, database and table count. It never overwrites an existing `.env`,
so running it twice is safe, and it starts nothing.

Then edit `Backend\.env` and set `DB_SERVER` to this machine's SQL Server
instance.

Python packages are **pinned** in `requirements.txt` to the versions this
application has been run and verified on. An unpinned list installs whatever
is newest on the day a colleague sets up a second machine, and the two
installations then differ in ways nobody chose.

## Running it

Two terminals. The backend must be started from the `Backend` folder —
`load_dotenv()` resolves `.env` relative to the working directory.

**Backend** (port 8001, so it can sit beside another plant's API on 8000):

```powershell
cd Backend
venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

The startup log states what it found — the schema table count, the equipment
registry, and the CORS origins it will accept. If the dashboard shows "Failed
to load data", check that line first: a browser origin missing from
`CORS_ORIGINS` is the usual cause.

**Frontend** (port 5175):

```powershell
cd Frontend
npm install
npm run dev -- --port 5175 --strictPort
```

Then open <http://localhost:5175>. `Frontend/.env` sets `VITE_API_URL`; it
defaults to `http://localhost:8001`.

Windows Authentication is used for SQL Server, so no credentials are stored.
`.env` is git-ignored and must never be committed.

---

## Giving someone a link instead

The historian lives on the plant machine and is reached over Windows
Authentication from that same machine - no username, no password, nothing
exposed to the network. So the dashboard cannot be hosted the usual way: a cloud
host would need the database copied out of the plant, which duplicates the
historian and goes stale the moment it is written.

The way round it is to publish the machine that already holds the data.

```
    client's browser  --HTTPS-->  Cloudflare edge
                                        |   (outbound connection only)
                                        v
                              cloudflared on the plant PC
                                        v
                              uvicorn :8001  -->  dashboard  +  /api/v1
                                        v
                              ACE15MW  (local, Windows Auth, read-only)
```

`SERVE_FRONTEND=true` makes the backend serve `Frontend/dist` as well, so one
process answers for both the dashboard and the API. One origin means one URL to
publish and no CORS to keep in step with it - the browser never makes a
cross-origin request. `Frontend/.env.production` leaves `VITE_API_URL` empty for
exactly that reason, and `api.js` keeps an empty value rather than falling back
to localhost.

The tunnel dials out, so this needs no port forwarding, no inbound firewall rule
and no static IP. The reader needs nothing installed.

### If the reader is on this network, skip the tunnel

```powershell
powershell -ExecutionPolicy Bypass -File .\host.ps1 -Lan -Port 8011
```

`-Lan` binds every interface instead of loopback and prints this machine's
address - `http://192.168.x.x:8011`. Nothing is published to the internet, there
is no account and no tunnel, and so there is nothing for a network policy to
refuse. This is the one to use whenever it is available.

Binding every interface is not sufficient on its own: Windows Firewall drops the
connection, and silently, which reads at the other end as a site that is down.
The script adds the rule when it is run elevated and prints it when it is not:

```powershell
New-NetFirewallRule -DisplayName '15 MW Meenakshi dashboard (8011)' -Direction Inbound -Protocol TCP -LocalPort 8011 -Action Allow -Profile Private,Domain
```

A quick tunnel is blocked on some networks by content policy. `cloudflared`
reports it as `failed to unmarshal quick Tunnel: invalid character '<'` - the
filter answered with an HTML block page where Cloudflare's JSON was expected.
That is a control somebody else set, so the answer is `-Lan`, or a named tunnel
on the organisation's own Cloudflare account, not a way around it.

```powershell
powershell -ExecutionPolicy Bypass -File .\host.ps1
```

That builds the front-end, starts the API in hosted mode, opens the tunnel and
prints the link. `-SkipBuild` reuses the existing `dist`; `-Port` moves the local
port. Ctrl+C takes it down.

`cloudflared` has to be on the machine first:

```powershell
winget install --id Cloudflare.cloudflared -e
```

### What this costs you

**The link is only up while that machine is awake and the script is running.**
It dies on sleep, reboot or a closed window. Surviving a reboot means installing
uvicorn and cloudflared as Windows services, which this script does not do.

**A quick tunnel is public and unauthenticated.** Anyone holding the address sees
the plant, and the address changes on every run. That is a demo, not a
deployment. For a real one, put a named tunnel on a Cloudflare account and gate
it with Cloudflare Access, which is free for up to fifty users and asks each
listed email address for a one-time code before anything loads.

Nothing about the data path changes either way: still `SELECT` with `(NOLOCK)`
against the local instance, still read-only, still no writes to the historian.

---

## Layout

```
Backend/
  app/
    site.py                     who this installation is; plant topology;
                                the equipment grouping and unit inference
    main.py                     app, CORS, startup (schema + registry)
    config.py                   nameplate capacity
    routers/
      dashboard.py              KPIs, trends, energy, temps, alarms
      reports_v2.py             equipment, tags, data, CSV/Excel export
      health.py                 /health, /db-test
    repositories/
      reports_repository.py     paged report queries; registry built at startup
    services/
      dedup.py                  one record per device+tag+second
      schema_cache.py           the schema, loaded once
      intervals.py              interval and aggregation rules
      report_excel.py           workbook generation
Frontend/
  src/
    utils/site.js               site name and location, one place
    pages/Dashboard             the operations dashboard
    pages/Reports               report builder and exports
    pages/Settings
```

### Duplicate handling

`services/dedup.py` is carried over deliberately. The same historian family
writes retransmitted polls at the other site — 4.55% of rows there — and the
guard costs nothing where it is not needed. One record is kept per
(device, tag, second), the blank reconnect snapshot losing to the one that
carries the live plant. No historian record is ever deleted or rewritten.

---

## What this version does not include

Scoped to the dashboard and the reports. Not built, and deliberately not
routed rather than left as menu entries that open empty pages:

- **Forecasting.** Needs months of history to validate honestly; the archive
  starts 2026-10-22.
- **DGR / MGR / YGR report formats.** The `DGR` table here has a different
  shape from the other site's, and its per-inverter columns carry spikes
  (2,340 MWh on 2026-11-30 against a metered 101.5), so it needs its own
  design rather than a port.
- **Scheduled email reports, saved reports, user management.**
- **Tracker and isolator pages.** This plant has no tracker rows.
