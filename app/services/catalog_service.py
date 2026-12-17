"""
catalog_service.py - warehouses, products and customers.

Every function builds a small `work(conn)` function with its SQL and hands
it to run_transaction(), which runs it in one transaction and retries it
on serialization errors or a lost connection (node failure).

Duplicate SKU / code / email: the UNIQUE constraint in the database
rejects it (SQLSTATE 23505) and main.py turns that into HTTP 409. We let
the database decide because two requests running at the same time on two
different nodes could both pass a "does it exist?" check in Python.
"""

from uuid import UUID

from psycopg.rows import dict_row

from app.errors import NotFoundError
from app.retry import run_transaction
from app.schemas import CustomerCreate, ProductCreate, WarehouseCreate
from app.utils import row_to_dict

# ------------------------------ warehouses -------------------------------

WAREHOUSE_COLUMNS = "warehouse_id, code, name, city, status, created_at"


def create_warehouse(data: WarehouseCreate) -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                INSERT INTO warehouses (code, name, city)
                VALUES (%s, %s, %s)
                RETURNING {WAREHOUSE_COLUMNS}
                """,
                (data.code.strip().upper(), data.name.strip(), data.city.strip()),
            )
            return row_to_dict(cur.fetchone())

    return run_transaction(work)


def list_warehouses() -> list[dict]:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SELECT {WAREHOUSE_COLUMNS} FROM warehouses ORDER BY code")
            return [row_to_dict(row) for row in cur.fetchall()]

    return run_transaction(work)


def get_warehouse_inventory(warehouse_id: UUID) -> dict:
    """All stock rows of one warehouse, with product details."""

    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SELECT {WAREHOUSE_COLUMNS} FROM warehouses WHERE warehouse_id = %s",
                        (warehouse_id,))
            warehouse = cur.fetchone()
            if warehouse is None:
                raise NotFoundError("Warehouse not found")

            cur.execute(
                """
                SELECT p.product_id, p.sku, p.name, i.quantity, i.reorder_level,
                       (i.quantity <= i.reorder_level) AS low_stock, i.updated_at
                FROM inventory AS i
                JOIN products  AS p ON p.product_id = i.product_id
                WHERE i.warehouse_id = %s
                ORDER BY p.sku
                """,
                (warehouse_id,),
            )
            items = [row_to_dict(row) for row in cur.fetchall()]

        return {"warehouse": row_to_dict(warehouse), "items": items}

    return run_transaction(work)


# ------------------------------- products --------------------------------

PRODUCT_COLUMNS = "product_id, sku, name, category, unit_price, status, created_at, updated_at"


def create_product(data: ProductCreate) -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                INSERT INTO products (sku, name, category, unit_price)
                VALUES (%s, %s, %s, %s)
                RETURNING {PRODUCT_COLUMNS}
                """,
                (data.sku.strip().upper(), data.name.strip(),
                 data.category.strip().lower(), data.unit_price),
            )
            return row_to_dict(cur.fetchone())

    return run_transaction(work)


def list_products(category: str | None, limit: int, offset: int) -> list[dict]:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            if category:
                cur.execute(
                    f"""
                    SELECT {PRODUCT_COLUMNS} FROM products
                    WHERE category = %s
                    ORDER BY sku LIMIT %s OFFSET %s
                    """,
                    (category.strip().lower(), limit, offset),
                )
            else:
                cur.execute(
                    f"SELECT {PRODUCT_COLUMNS} FROM products ORDER BY sku LIMIT %s OFFSET %s",
                    (limit, offset),
                )
            return [row_to_dict(row) for row in cur.fetchall()]

    return run_transaction(work)


def get_product(product_id: UUID) -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SELECT {PRODUCT_COLUMNS} FROM products WHERE product_id = %s",
                        (product_id,))
            product = cur.fetchone()
        if product is None:
            raise NotFoundError("Product not found")
        return row_to_dict(product)

    return run_transaction(work)


def get_product_stock(product_id: UUID) -> dict:
    """Stock of one product in every warehouse + the total."""

    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT product_id, sku, name FROM products WHERE product_id = %s",
                        (product_id,))
            product = cur.fetchone()
            if product is None:
                raise NotFoundError("Product not found")

            cur.execute(
                """
                SELECT w.warehouse_id, w.code, w.city, i.quantity, i.reorder_level
                FROM inventory  AS i
                JOIN warehouses AS w ON w.warehouse_id = i.warehouse_id
                WHERE i.product_id = %s
                ORDER BY w.code
                """,
                (product_id,),
            )
            stock = [row_to_dict(row) for row in cur.fetchall()]

        total = sum(row["quantity"] for row in stock)
        return {**row_to_dict(product), "total_quantity": total, "warehouses": stock}

    return run_transaction(work)


# ------------------------------- customers -------------------------------

CUSTOMER_COLUMNS = "customer_id, full_name, email, phone, created_at"


def create_customer(data: CustomerCreate) -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                INSERT INTO customers (full_name, email, phone)
                VALUES (%s, %s, %s)
                RETURNING {CUSTOMER_COLUMNS}
                """,
                (data.full_name.strip(), str(data.email).lower(), data.phone),
            )
            return row_to_dict(cur.fetchone())

    return run_transaction(work)


def list_customers(limit: int, offset: int) -> list[dict]:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {CUSTOMER_COLUMNS} FROM customers ORDER BY email LIMIT %s OFFSET %s",
                (limit, offset),
            )
            return [row_to_dict(row) for row in cur.fetchall()]

    return run_transaction(work)


def get_customer(customer_id: UUID) -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SELECT {CUSTOMER_COLUMNS} FROM customers WHERE customer_id = %s",
                        (customer_id,))
            customer = cur.fetchone()
        if customer is None:
            raise NotFoundError("Customer not found")
        return row_to_dict(customer)

    return run_transaction(work)
