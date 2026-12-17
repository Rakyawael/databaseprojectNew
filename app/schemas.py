"""
schemas.py - the shape of the JSON the API accepts.

Pydantic checks every request BEFORE it reaches the database. Wrong data
(missing field, negative quantity, invalid UUID ...) is rejected with
HTTP 422 and a clear message, instead of causing a database error.
"""

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, model_validator

# One shared rule for idempotency keys: 8-100 characters.
# Tip for clients: use str(uuid.uuid4()).
IdempotencyKey = Annotated[str, Field(min_length=8, max_length=100)]


# ----------------------------- catalogue ---------------------------------

class WarehouseCreate(BaseModel):
    code: str = Field(min_length=2, max_length=20, examples=["ALX-02"])
    name: str = Field(min_length=2, max_length=120)
    city: str = Field(min_length=2, max_length=80)


class ProductCreate(BaseModel):
    sku: str = Field(min_length=3, max_length=40, examples=["SKU-CAM-009"])
    name: str = Field(min_length=2, max_length=150)
    category: str = Field(default="general", min_length=2, max_length=50)
    unit_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class CustomerCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=30)


# ----------------------------- stock changes -----------------------------

class RestockRequest(BaseModel):
    """Add units of a product to a warehouse (goods received)."""
    warehouse_id: UUID
    product_id: UUID
    quantity: int = Field(gt=0, le=1_000_000)
    note: str | None = Field(default=None, max_length=200)
    idempotency_key: IdempotencyKey


class StockTransferRequest(BaseModel):
    """Move units of one product from one warehouse to another."""
    from_warehouse_id: UUID
    to_warehouse_id: UUID
    product_id: UUID
    quantity: int = Field(gt=0, le=1_000_000)
    idempotency_key: IdempotencyKey

    @model_validator(mode="after")
    def warehouses_must_differ(self):
        if self.from_warehouse_id == self.to_warehouse_id:
            raise ValueError("from_warehouse_id and to_warehouse_id must be different")
        return self


# ----------------------------- orders ------------------------------------

class OrderItemIn(BaseModel):
    product_id: UUID
    quantity: int = Field(gt=0, le=10_000)


class OrderCreate(BaseModel):
    customer_id: UUID
    warehouse_id: UUID
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)
    idempotency_key: IdempotencyKey

    @model_validator(mode="after")
    def no_duplicate_products(self):
        product_ids = [item.product_id for item in self.items]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("Each product may appear only once in an order; "
                             "put the total quantity on one line")
        return self
