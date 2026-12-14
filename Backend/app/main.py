# app/main.py
"""
FastAPI application for 15 MW Meenakshi, Sivagangai District, Tamil Nadu.

Scope of this first version: the dashboard and the reports. The equipment
registry is built from the live schema on startup rather than written out, so
the 89 historian tables - four inverters, sixty combiner boxes, the metering and
switchgear, and the weather station - are discovered rather than listed.
"""

import logging
import os
import sys
from contextlib import asynccontextmanager

# Read .env before anything else looks at the environment. load_dotenv resolves
# relative to the working directory, so the server has to be started from the
# Backend folder - the README says so, and the startup log prints what it found.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:                                # noqa: BLE001
    pass

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app import site

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("Starting %s - %s", site.SITE_NAME, site.SITE_LOCATION)

    # Load the schema once, then derive the equipment registry from it. Both are
    # best-effort: a database that is briefly unreachable must not stop the
    # process from coming up, because then nothing can report why it is down.
    try:
        from app.database.session import SessionLocal
        from app.services import schema_cache
        from app.repositories.reports_repository import init_registry

        db = SessionLocal()
        try:
            n_tables = schema_cache.load_all(db)
            n_types = init_registry(db)
            logger.info("Schema cache: %d tables. Equipment types: %d.", n_tables, n_types)
        finally:
            db.close()
    except Exception as exc:                      # noqa: BLE001
        logger.error("Startup schema load failed (continuing): %s", exc)

    # The report folders exist from the moment the backend is up, so the client
    # opening the reports folder finds all four even before a first export.
    try:
        from app.services import report_store
        made = report_store.ensure_equipment_folders()
        logger.info("Report folders ready under %s: %s",
                    report_store.root(), ", ".join(os.path.basename(p) for p in made))
    except Exception as exc:                      # noqa: BLE001
        logger.warning("Could not prepare the report folders: %s", exc)

    logger.info("Application startup complete. Ready to accept requests.")
    yield

    from app.database.session import engine
    logger.info("Shutting down — disposing database connection pool.")
    engine.dispose()
    logger.info("Shutdown complete.")


# Interactive docs enumerate every route and schema, which is reconnaissance for
# anyone who can reach the host. On by default for local work, off in production.
_env = (os.getenv("APP_ENV") or os.getenv("ENV") or "development").strip().lower()
_docs_default = "false" if _env in ("production", "prod") else "true"
ENABLE_API_DOCS = os.getenv("ENABLE_API_DOCS", _docs_default).strip().lower() in ("1", "true", "yes")

app = FastAPI(
    title=f"{site.SITE_NAME} Monitoring API",
    # Public whenever the docs are served, so it carries no infrastructure
    # detail: no server name, no database, no auth mode.
    description=(
        f"Monitoring and reporting backend for the {site.PLANT_CAPACITY_MW:g} MW "
        f"solar plant at {site.SITE_LOCATION}."
    ),
    version="1.0.0",
    docs_url="/docs" if ENABLE_API_DOCS else None,
    redoc_url="/redoc" if ENABLE_API_DOCS else None,
    openapi_url="/openapi.json" if ENABLE_API_DOCS else None,
    lifespan=lifespan,
)

# ── CORS ──────────────────────────────────────────────────────────────────────
cors_origins_raw = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000")
cors_origins = [o.strip() for o in cors_origins_raw.split(",") if o.strip()]

# A wildcard combined with credentials is rejected by browsers and, worse,
# invites a deployment that believes it is locked down when it is not.
if "*" in cors_origins:
    raise RuntimeError(
        "CORS_ORIGINS must list explicit origins — '*' cannot be combined with "
        "credentialed requests. Set CORS_ORIGINS to the exact frontend URL(s)."
    )
logger.info("CORS allowed origins: %s", cors_origins)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["*"],
    # A header the browser may READ must be listed here. CORSMiddleware sets
    # Access-Control-Expose-Headers from this list and overwrites whatever an
    # individual response put there, so the CSV export's X-Report-* headers were
    # invisible to JavaScript until they were added.
    expose_headers=[
        "X-Total-Count", "Content-Disposition",
        "X-Report-Filename", "X-Report-Path", "X-Report-Store-Error",
    ],
)


# ── Exception handlers ────────────────────────────────────────────────────────
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_r: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": "Validation error", "errors": [
            {"field": " -> ".join(str(x) for x in e["loc"]),
             "message": e["msg"], "type": e["type"]} for e in exc.errors()]},
    )


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(_r: Request, exc: SQLAlchemyError):
    logger.error("Unhandled SQLAlchemy error: %s", exc, exc_info=True)
    return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        content={"detail": "A database error occurred. Please try again."})


@app.exception_handler(Exception)
async def generic_exception_handler(_r: Request, exc: Exception):
    logger.error("Unhandled exception: %s", exc, exc_info=True)
    return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        content={"detail": "An internal server error occurred."})


# ── Routers ───────────────────────────────────────────────────────────────────
from app.routers import health, dashboard, reports_v2, saved_reports   # noqa: E402
from app.routers import generation as generation_router                 # noqa: E402

app.include_router(health.router)
app.include_router(dashboard.router,  prefix="/api/v1")
app.include_router(reports_v2.router, prefix="/api/v1")
app.include_router(saved_reports.router, prefix="/api/v1")
app.include_router(generation_router.router, prefix="/api/v1")


@app.get("/", tags=["Health"], summary="Who this installation is")
def root():
    return {
        "site":        site.SITE_NAME,
        "location":    site.SITE_LOCATION,
        "capacity_mw": site.PLANT_CAPACITY_MW,
        "status":      "ok",
        "docs":        "/docs" if ENABLE_API_DOCS else None,
    }
