"""
reports.py - health checks and the data consistency report.
"""

from fastapi import APIRouter

from app.services import report_service

router = APIRouter(tags=["Health & Reports"])


@router.get("/health")
def health():
    """Is the API process running? (does not touch the database)"""
    return {"status": "healthy"}


@router.get("/health/db")
def database_health():
    """Can we reach the database, and which node answered?

    If the database cannot be reached, main.py's error handlers answer
    503 Service Unavailable.
    """
    return {"status": "connected", **report_service.database_info()}


@router.get("/reports/consistency")
def consistency():
    """Proof that no stock was lost or duplicated (should be consistent=true)."""
    return report_service.consistency_report()
