"""
inventory.py - HTTP endpoints that change or report stock levels.

Status codes for idempotent requests:
  201 Created -> the work was done now
  200 OK      -> same idempotency_key seen before; the saved response is
                 returned and nothing was changed ("idempotent_replay": true)
"""

from fastapi import APIRouter, Query, Response

from app.schemas import RestockRequest, StockTransferRequest
from app.services import inventory_service

router = APIRouter(prefix="/inventory", tags=["Inventory"])


@router.post("/restock", status_code=201)
def restock(request: RestockRequest, response: Response):
    result = inventory_service.restock(request)
    if result.get("idempotent_replay"):
        response.status_code = 200
    return result


@router.post("/transfer", status_code=201)
def transfer_stock(request: StockTransferRequest, response: Response):
    result = inventory_service.transfer_stock(request)
    if result.get("idempotent_replay"):
        response.status_code = 200
    return result


@router.get("/low-stock")
def low_stock(limit: int = Query(default=100, ge=1, le=1000)):
    return inventory_service.low_stock(limit)
