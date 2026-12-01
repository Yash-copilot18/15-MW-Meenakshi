# setup.ps1 — one-time setup for a new machine.
#
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
#
# Creates the backend virtual environment, installs the pinned Python and Node
# dependencies, and copies the .env templates if they are not already there.
# It never overwrites an existing .env, so running it twice is safe.
#
# It does not start anything. The README says how to run the two servers.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

function Step($t) { Write-Output ""; Write-Output ("=" * 64); Write-Output $t; Write-Output ("=" * 64) }

Step "Python"
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { throw "python is not on PATH. Install Python 3.13 and try again." }
python -V

$backend = Join-Path $root "Backend"
$venvPy  = Join-Path $backend "venv\Scripts\python.exe"

if (Test-Path $venvPy) {
    Write-Output "venv already present - reusing it."
} else {
    Write-Output "Creating Backend\venv ..."
    python -m venv (Join-Path $backend "venv")
}

Step "Python dependencies"
& $venvPy -m pip install --upgrade pip --quiet --disable-pip-version-check
& $venvPy -m pip install -r (Join-Path $backend "requirements.txt") --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

Step "Backend .env"
$envFile = Join-Path $backend ".env"
if (Test-Path $envFile) {
    Write-Output "Backend\.env already exists - left untouched."
} else {
    Copy-Item (Join-Path $backend ".env.example") $envFile
    Write-Output "Copied .env.example -> Backend\.env"
    Write-Output "EDIT IT: set DB_SERVER to this machine's SQL Server instance."
}

Step "ODBC driver"
try {
    $drivers = Get-OdbcDriver -Platform 64-bit | Where-Object { $_.Name -like "*SQL Server*" }
    if ($drivers) { $drivers | Select-Object -ExpandProperty Name }
    else { Write-Output "No SQL Server ODBC driver found - install 'ODBC Driver 17 for SQL Server'." }
} catch { Write-Output "Could not list ODBC drivers." }

Step "Node dependencies"
$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) { throw "node is not on PATH. Install Node 18 or newer and try again." }
node -v
Push-Location (Join-Path $root "Frontend")
try {
    npm install --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
    if (-not (Test-Path ".env")) {
        Copy-Item ".env.example" ".env"
        Write-Output "Copied .env.example -> Frontend\.env"
    } else {
        Write-Output "Frontend\.env already exists - left untouched."
    }
} finally { Pop-Location }

Step "Database check"
# Run from Backend: load_dotenv resolves .env against the working directory.
Push-Location $backend
try {
    & $venvPy -c @"
from dotenv import load_dotenv; load_dotenv()
from app.database.session import SessionLocal
from sqlalchemy import text
db = SessionLocal()
print('connected OK')
print('server  :', db.execute(text('SELECT @@SERVERNAME')).scalar())
print('database:', db.execute(text('SELECT DB_NAME()')).scalar())
print('tables  :', db.execute(text('SELECT COUNT(*) FROM sys.tables')).scalar())
"@
} catch {
    Write-Output "Database check failed. Fix DB_SERVER in Backend\.env, then re-run."
} finally { Pop-Location }

Step "Done"
Write-Output "Start the backend:   cd Backend;  venv\Scripts\python -m uvicorn app.main:app --port 8001"
Write-Output "Start the frontend:  cd Frontend; npm run dev -- --port 5175 --strictPort"
Write-Output "Then open http://localhost:5175"
