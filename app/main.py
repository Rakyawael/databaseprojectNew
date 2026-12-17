"""
main.py - creates the FastAPI app.

Run it with:
    uvicorn app.main:app --host 0.0.0.0 --port 8000
Then open http://localhost:8000/docs to try every endpoint in the browser.

This file also turns errors into clean HTTP responses in ONE place, so the
route functions do not need try/except blocks:

    our business errors (app/errors.py)    -> 400 / 404 / 409 / 422
    duplicate value     (SQLSTATE 23505)   -> 409 Conflict
    missing reference   (SQLSTATE 23503)   -> 404 Not Found
    CHECK failed        (SQLSTATE 23514)   -> 400 Bad Request
    database unreachable / still failing
      after all retries                    -> 503 Service Unavailable
    anything else from the database        -> 500 Internal Server Error
"""

import logging
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg import errors as pg_errors
from psycopg_pool import PoolTimeout

from app.database import close_pool, open_pool
from app.errors import AppError
from app.routes import catalog, inventory, orders, reports

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("inventory.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    open_pool()      # runs once at start-up
    yield
    close_pool()     # runs once at shut-down


app = FastAPI(
    title="Distributed Store Inventory API",
    description="Commercial store inventory system on a CockroachDB cluster "
                "(retries, idempotent requests, connection failover).",
    version="2.0.0",
    lifespan=lifespan,
)

app.include_router(reports.router)
app.include_router(catalog.router)
app.include_router(inventory.router)
app.include_router(orders.router)


@app.get("/", tags=["Health & Reports"])
def home():
    return {"message": "Distributed Store Inventory API is running", "docs": "/docs"}


# ---------------------------------------------------------------------------
# Error handlers. FastAPI picks the handler of the most specific class, e.g.
# UniqueViolation uses its own handler, other psycopg errors use psycopg.Error.
# ---------------------------------------------------------------------------

@app.exception_handler(AppError)
async def app_error_handler(request: Request, error: AppError):
    return JSONResponse(status_code=error.status_code, content={"detail": error.message})


@app.exception_handler(pg_errors.UniqueViolation)
async def unique_violation_handler(request: Request, error: pg_errors.UniqueViolation):
    constraint = error.diag.constraint_name or "unique constraint"
    return JSONResponse(status_code=409,
                        content={"detail": f"Already exists (violates {constraint})"})


@app.exception_handler(pg_errors.ForeignKeyViolation)
async def foreign_key_handler(request: Request, error: pg_errors.ForeignKeyViolation):
    constraint = error.diag.constraint_name or "foreign key"
    return JSONResponse(status_code=404,
                        content={"detail": f"Referenced record does not exist ({constraint})"})


@app.exception_handler(pg_errors.CheckViolation)
async def check_violation_handler(request: Request, error: pg_errors.CheckViolation):
    constraint = error.diag.constraint_name or "check constraint"
    return JSONResponse(status_code=400,
                        content={"detail": f"Invalid data (violates {constraint})"})


@app.exception_handler(PoolTimeout)
async def pool_timeout_handler(request: Request, error: PoolTimeout):
    logger.error("No database connection available: %s", error)
    return JSONResponse(status_code=503,
                        content={"detail": "Database busy or unreachable, please retry"})


@app.exception_handler(psycopg.OperationalError)
async def operational_error_handler(request: Request, error: psycopg.OperationalError):
    # Reached only if the error is still there after all retries.
    logger.error("Database unavailable after retries: %s", error)
    return JSONResponse(status_code=503,
                        content={"detail": "Database temporarily unavailable, please retry"})


@app.exception_handler(psycopg.Error)
async def database_error_handler(request: Request, error: psycopg.Error):
    logger.exception("Unexpected database error (sqlstate=%s)", error.sqlstate)
    return JSONResponse(status_code=500, content={"detail": "Database error"})
