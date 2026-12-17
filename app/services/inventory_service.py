"""
inventory_service.py - change stock levels safely.

Two write operations, both:
  * run in ONE transaction (all-or-nothing),
  * are retried automatically by run_transaction() on 40001 / node failure,
  * are idempotent (same idempotency_key = done only once),
  * write a row in stock_movements for every change, so the history always
    adds up to the current quantity.

Locking rule used everywhere in this project:
  when a transaction must lock several inventory rows, it locks them in a
  FIXED order (sorted by id) with SELECT ... FOR UPDATE. Two transactions
  that lock rows in the same order cannot wait on each other in a circle,
  which keeps conflicts (and retries) low.
"""

from uuid import UUID

from psycopg.rows import dict_row

from app.errors import BadRequestError, NotFoundError, OutOfStockError
from app.idempotency import claim_key, complete_key, request_hash
from app.retry import run_transaction
from app.schemas import RestockRequest, StockTransferRequest
from app.utils import row_to_dict


def _require_active_warehouse(cur, warehouse_id: UUID, label: str = "Warehouse") -> None:
    cur.execute("SELECT status FROM warehouses WHERE warehouse_id = %s", (warehouse_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFoundError(f"{label} not found")
    if row["status"] != "active":
        raise BadRequestError(f"{label} is not active")


def _require_product(cur, product_id: UUID) -> None:
    cur.execute("SELECT 1 FROM products WHERE product_id = %s", (product_id,))
    if cur.fetchone() is None:
        raise NotFoundError("Product not found")


def _add_stock(cur, warehouse_id: UUID, product_id: UUID, quantity: int) -> int:
    """Add units to a stock row, creating the row if it does not exist yet.

    INSERT ... ON CONFLICT DO UPDATE is an "upsert": one statement that
    either inserts a new row or adds to the existing one. Returns the new
    quantity.
    """
    cur.execute(
        """
        INSERT INTO inventory (warehouse_id, product_id, quantity)
        VALUES (%s, %s, %s)
        ON CONFLICT (warehouse_id, product_id)
        DO UPDATE SET quantity   = inventory.quantity + excluded.quantity,
                      updated_at = now()
        RETURNING quantity
        """,
        (warehouse_id, product_id, quantity),
    )
    return cur.fetchone()["quantity"]


def _record_movement(cur, warehouse_id, product_id, change, reason, order_id=None, note=None):
    """Append one row to the stock history."""
    cur.execute(
        """
        INSERT INTO stock_movements
            (warehouse_id, product_id, quantity_change, reason, order_id, note)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (warehouse_id, product_id, change, reason, order_id, note),
    )


# ------------------------------ restock ----------------------------------

def restock(request: RestockRequest) -> dict:
    """Goods received: add `quantity` units to a warehouse."""
    payload = request.model_dump(mode="json", exclude={"idempotency_key"})
    req_hash = request_hash("restock", payload)

    def work(conn):
        # 1. Idempotency: was this exact request already done?
        saved = claim_key(conn, request.idempotency_key, "restock", req_hash)
        if saved is not None:
            return saved

        with conn.cursor(row_factory=dict_row) as cur:
            # 2. Validate.
            _require_active_warehouse(cur, request.warehouse_id)
            _require_product(cur, request.product_id)

            # 3. Change stock + write history.
            new_quantity = _add_stock(cur, request.warehouse_id, request.product_id,
                                      request.quantity)
            _record_movement(cur, request.warehouse_id, request.product_id,
                             request.quantity, "restock", note=request.note)

        response = {
            "operation": "restock",
            "warehouse_id": str(request.warehouse_id),
            "product_id": str(request.product_id),
            "quantity_added": request.quantity,
            "new_quantity": new_quantity,
            "idempotent_replay": False,
        }
        # 4. Save the response for future retries of the same key.
        complete_key(conn, request.idempotency_key, response)
        return response

    return run_transaction(work)


# --------------------------- stock transfer ------------------------------

def transfer_stock(request: StockTransferRequest) -> dict:
    """Move units of one product from one warehouse to another."""
    payload = request.model_dump(mode="json", exclude={"idempotency_key"})
    req_hash = request_hash("stock_transfer", payload)

    def work(conn):
        saved = claim_key(conn, request.idempotency_key, "stock_transfer", req_hash)
        if saved is not None:
            return saved

        with conn.cursor(row_factory=dict_row) as cur:
            _require_active_warehouse(cur, request.from_warehouse_id, "Source warehouse")
            _require_active_warehouse(cur, request.to_warehouse_id, "Destination warehouse")
            _require_product(cur, request.product_id)

            # Lock the stock rows of BOTH warehouses, always in warehouse_id
            # order (see the locking rule at the top of this file).
            cur.execute(
                """
                SELECT warehouse_id, quantity
                FROM inventory
                WHERE product_id = %s AND warehouse_id IN (%s, %s)
                ORDER BY warehouse_id
                FOR UPDATE
                """,
                (request.product_id, request.from_warehouse_id, request.to_warehouse_id),
            )
            quantities = {row["warehouse_id"]: row["quantity"] for row in cur.fetchall()}

            available = quantities.get(request.from_warehouse_id, 0)
            if available < request.quantity:
                raise OutOfStockError(
                    f"Not enough stock in the source warehouse: "
                    f"available {available}, requested {request.quantity}"
                )

            # Remove from source. The "quantity >= %s" condition and the
            # CHECK (quantity >= 0) constraint are extra safety nets.
            cur.execute(
                """
                UPDATE inventory
                SET quantity = quantity - %s, updated_at = now()
                WHERE warehouse_id = %s AND product_id = %s AND quantity >= %s
                RETURNING quantity
                """,
                (request.quantity, request.from_warehouse_id, request.product_id,
                 request.quantity),
            )
            source_row = cur.fetchone()
            if source_row is None:
                raise OutOfStockError("Not enough stock in the source warehouse")

            # Add to destination (creates the row if needed).
            destination_quantity = _add_stock(cur, request.to_warehouse_id,
                                              request.product_id, request.quantity)

            # History: one row out, one row in.
            _record_movement(cur, request.from_warehouse_id, request.product_id,
                             -request.quantity, "transfer_out",
                             note=f"to {request.to_warehouse_id}")
            _record_movement(cur, request.to_warehouse_id, request.product_id,
                             request.quantity, "transfer_in",
                             note=f"from {request.from_warehouse_id}")

        response = {
            "operation": "stock_transfer",
            "product_id": str(request.product_id),
            "from_warehouse_id": str(request.from_warehouse_id),
            "to_warehouse_id": str(request.to_warehouse_id),
            "quantity": request.quantity,
            "from_new_quantity": source_row["quantity"],
            "to_new_quantity": destination_quantity,
            "idempotent_replay": False,
        }
        complete_key(conn, request.idempotency_key, response)
        return response

    return run_transaction(work)


# ------------------------------ reports ----------------------------------

def low_stock(limit: int) -> list[dict]:
    """Stock rows at or below their reorder level (time to order more)."""

    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT w.code AS warehouse_code, w.warehouse_id,
                       p.sku, p.product_id, p.name,
                       i.quantity, i.reorder_level
                FROM inventory  AS i
                JOIN products   AS p ON p.product_id   = i.product_id
                JOIN warehouses AS w ON w.warehouse_id = i.warehouse_id
                WHERE i.quantity <= i.reorder_level
                ORDER BY i.quantity, w.code, p.sku
                LIMIT %s
                """,
                (limit,),
            )
            return [row_to_dict(row) for row in cur.fetchall()]

    return run_transaction(work)
