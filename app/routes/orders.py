"""
orders.py - HTTP endpoints for customer orders.
"""

from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.schemas import OrderCreate
from app.services import order_service

router = APIRouter(tags=["Orders"])


@router.post("/orders", status_code=201)
def place_order(request: OrderCreate, response: Response):
    result = order_service.place_order(request)
    if result.get("idempotent_replay"):
        response.status_code = 200   # replay of an order that already exists
    return result


@router.get("/orders/{order_id}")
def get_order(order_id: UUID):
    return order_service.get_order(order_id)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: UUID):
    return order_service.cancel_order(order_id)


@router.get("/customers/{customer_id}/orders")
def customer_orders(customer_id: UUID, limit: int = Query(default=20, ge=1, le=200)):
    return order_service.list_customer_orders(customer_id, limit)
