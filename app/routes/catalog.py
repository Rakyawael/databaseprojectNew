"""
catalog.py - HTTP endpoints for warehouses, products and customers.

The route functions are thin: they only call a service function.
Errors are turned into HTTP responses centrally in main.py.
"""

from uuid import UUID

from fastapi import APIRouter, Query

from app.schemas import CustomerCreate, ProductCreate, WarehouseCreate
from app.services import catalog_service

router = APIRouter()


# ------------------------------ warehouses -------------------------------

@router.post("/warehouses", status_code=201, tags=["Warehouses"])
def create_warehouse(data: WarehouseCreate):
    return catalog_service.create_warehouse(data)


@router.get("/warehouses", tags=["Warehouses"])
def list_warehouses():
    return catalog_service.list_warehouses()


@router.get("/warehouses/{warehouse_id}/inventory", tags=["Warehouses"])
def warehouse_inventory(warehouse_id: UUID):
    return catalog_service.get_warehouse_inventory(warehouse_id)


# ------------------------------- products --------------------------------

@router.post("/products", status_code=201, tags=["Products"])
def create_product(data: ProductCreate):
    return catalog_service.create_product(data)


@router.get("/products", tags=["Products"])
def list_products(
    category: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return catalog_service.list_products(category, limit, offset)


@router.get("/products/{product_id}", tags=["Products"])
def get_product(product_id: UUID):
    return catalog_service.get_product(product_id)


@router.get("/products/{product_id}/stock", tags=["Products"])
def get_product_stock(product_id: UUID):
    return catalog_service.get_product_stock(product_id)


# ------------------------------- customers -------------------------------

@router.post("/customers", status_code=201, tags=["Customers"])
def create_customer(data: CustomerCreate):
    return catalog_service.create_customer(data)


@router.get("/customers", tags=["Customers"])
def list_customers(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return catalog_service.list_customers(limit, offset)


@router.get("/customers/{customer_id}", tags=["Customers"])
def get_customer(customer_id: UUID):
    return catalog_service.get_customer(customer_id)
