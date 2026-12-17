"""
order_service.py - placing and cancelling customer orders.

Placing an order is the most important transaction in the app. Everything
below happens in ONE database transaction:

  1. claim the idempotency key (or return the saved response)
  2. check the customer, the warehouse and the products
  3. lock the stock rows of the ordered products (FOR UPDATE, sorted)
  4. check there is enough stock for EVERY line
  5. create the order + its lines
  6. remove the stock + write the stock history
  7. save the response under the idempotency key
  COMMIT

If two customers try to buy the last unit at the same time, only one can
win: the second one either waits for the lock and then sees 0 units (409
"out of stock"), or gets a 40001 error and is retried automatically by
run_transaction(), and then sees 0 units. Stock can never go below 0 (and
the CHECK constraint guarantees it even if the code had a bug).
"""


# Decimal is used for accurate calculations, especially money.
from decimal import Decimal

# UUID is used for unique IDs, such as order IDs.
from uuid import UUID

# Allows database rows to be returned as dictionaries.
from psycopg.rows import dict_row

# Import custom errors used when something goes wrong.
from app.errors import BadRequestError, NotFoundError, OutOfStockError

# Functions used to prevent duplicate requests.
from app.idempotency import claim_key, complete_key, request_hash

# Function used to retry failed database transactions.
from app.retry import run_transaction

# Defines the required data when creating a new order.
from app.schemas import OrderCreate

# Converts database rows into Python dictionaries.
from app.utils import row_to_dict


# Defines two decimal places for money calculations.
CENTS = Decimal("0.01")


# Function that retrieves one order and its products from the database.
# cur = database cursor used to execute SQL queries.
# order_id = ID of the order we want to retrieve.
# dict | None means the function returns a dictionary or None if not found.
#_load_order(): Receives an order ID
#Query 1: orders
#Get customer, warehouse, status and total price.
#Does the order exist?No Return None Yes Continue
#Query 2: order_items + products
#Get the products and quantities using JOIN, Return complete order
#Order information + list of products.
def _load_order(cur, order_id: UUID) -> dict | None:

    # First SQL query: get the main information about the order.
    cur.execute(
        """
        SELECT order_id, customer_id, warehouse_id, status, total_amount,
               created_at, updated_at
        FROM orders
        WHERE order_id = %s
        """,
        (order_id,),  # Pass the order ID into the SQL query.
    )

    # Get the matching order from the database.
    order = cur.fetchone()

    # If the order does not exist, return None.
    if order is None:
        return None

    # Second SQL query: get all products belonging to this order.
    cur.execute(
        """
        SELECT oi.product_id, p.sku, p.name, oi.quantity, oi.unit_price,
               (oi.quantity * oi.unit_price) AS line_total
        FROM order_items AS oi
        JOIN products AS p ON p.product_id = oi.product_id
        WHERE oi.order_id = %s
        ORDER BY p.sku
        """,
        (order_id,),  # Get products belonging to this specific order.
    )

    # Retrieve all products and convert each row into a dictionary.
    items = [row_to_dict(row) for row in cur.fetchall()]

    # Combine the main order information with its products.
    # Return everything as one dictionary.
    return {**row_to_dict(order), "items": items}

# ------------------------------ place order ------------------------------

#Receive an order → Validate it → Check stock → Create order → Decrease stock → Save everything.
#1. Receiving the order
def place_order(request: OrderCreate) -> dict:
    #First line:Converts the request into a normal Python dictionary with JSON-compatible values.
    # It excludes idempotency_key because that key is used separately to identify the request.
    # Second line:Creates a hash (a digital fingerprint) of the request.
    # Why?To recognize whether someone is reusing the same idempotency key with different order information.
    # For example:First request: 2 laptops,Second request: 5 laptops,Same idempotency key.
    # The system can detect that the requests are different.
    payload = request.model_dump(mode="json", exclude={"idempotency_key"})
    req_hash = request_hash("place_order", payload)

    # product_id -> quantity wanted, and the ids in a fixed (sorted) order
    #3. Preparing the products
    #The first line creates a dictionary connecting each product ID to its requested quantity.
    wanted = {item.product_id: item.quantity for item in request.items}
    product_ids = sorted(wanted)

#This is an internal function inside place_order().
# work contains the actual purchasing process,conn represents the database connection.
#The entire function will be executed through run_transaction() later.
#This is important because all the database changes should belong to one transaction.
    def work(conn):
        # 1. Idempotency
        #This is one of the most important parts of your distributed database project.
        # Imagine:1. Customer clicks Buy,2. The order is successfully created.
        # 3. The internet disconnects before the customer receives the response.
        # 4. Customer clicks Buy again.We don't want two orders!
        # claim_key() checks whether this request has already been completed.
        # If it was completed, saved contains the previous response.
        # If it is a new request, the function continues.
        # Why is this important? It prevents duplicate purchases when customers retry requests.
        saved = claim_key(conn, request.idempotency_key, "place_order", req_hash)
        if saved is not None:
            return saved

#A cursor is the tool Python uses to execute SQL queries and retrieve database results.
        with conn.cursor(row_factory=dict_row) as cur:
            # 2. Validate customer, warehouse and products.
            #Before creating the order, the system must make sure everything is valid.
            #A. Check the customer The application searches for the customer.
            # If the customer exists, continue.If the customer doesn't exist, raise an error.
            # SELECT 1 simply checks whether a matching record exists. We don't need to retrieve all customer information.
            cur.execute("SELECT 1 FROM customers WHERE customer_id = %s",
                        (request.customer_id,))
            if cur.fetchone() is None:
                raise NotFoundError("Customer not found")

#B. Check the warehouse,The application retrieves the warehouse status,Checks whether the warehouse exists.
#Checks whether the warehouse is active,A customer cannot purchase products from an inactive warehouse.
            cur.execute("SELECT status FROM warehouses WHERE warehouse_id = %s",
                        (request.warehouse_id,))
            warehouse = cur.fetchone()
            if warehouse is None:
                raise NotFoundError("Warehouse not found")
            if warehouse["status"] != "active":
                raise BadRequestError("Warehouse is not active")

#This query retrieves all requested products from the products table,
#ANY(%s) allows us to search for multiple product IDs,Collects all returned products in a dictionary.
            cur.execute(
                """
                SELECT product_id, sku, name, unit_price, status
                FROM products
                WHERE product_id = ANY(%s)
                """,
                (product_ids,),
            )
            products = {row["product_id"]: row for row in cur.fetchall()}
            #Checks each requested product.
            for product_id in product_ids:
                product = products.get(product_id)
                #If the product doesn't exist, return an error.
                if product is None:
                    raise NotFoundError(f"Product {product_id} not found")
                #If the product is discontinued or inactive, reject the order.
                if product["status"] != "active":
                    raise BadRequestError(f"Product {product['sku']} is discontinued")
#So far, we have checked:
# Customer exists.
# Warehouse exists and is active.
# Products exist and are active.

            # 3. Lock the stock rows, sorted by product_id.
            #This query retrieves the available stock and locks the selected inventory rows.
            # Why do we need locking?Imagine: Available laptops = 1.
            # Customer A wants 1 laptop, Customer B wants 1 laptop.Both customers place their orders simultaneously.
            # Without proper concurrency control, both might try to purchase the same laptop.
            # FOR UPDATE locks the selected rows while the transaction is working with them.
            # The second transaction must wait or encounter a transaction conflict.
            # ORDER BY product_id makes the locking order consistent, reducing deadlock risks.
            cur.execute(
                """
                SELECT product_id, quantity
                FROM inventory
                WHERE warehouse_id = %s AND product_id = ANY(%s)
                ORDER BY product_id
                FOR UPDATE
                """,
                (request.warehouse_id, product_ids),
            )
            #Stores the available stock in a dictionary.
            stock = {row["product_id"]: row["quantity"] for row in cur.fetchall()}

            # 4. Enough stock for every line? 9. Check whether enough stock exists
            #The application compares:available: Current stock, wanted: Requested quantity.
            for product_id in product_ids:
                available = stock.get(product_id, 0)
                if available < wanted[product_id]:
                    raise OutOfStockError(
                        f"Not enough stock for {products[product_id]['sku']}: "
                        f"available {available}, requested {wanted[product_id]}"
                    )

            # 5. Create the order. Prices come from the database, never from
            #    the client, so a client cannot choose its own price.
            #10. Calculate the total order price
            total = sum(
                (products[pid]["unit_price"] * wanted[pid] for pid in product_ids),
                Decimal("0"),
            ).quantize(CENTS)

#11. Create the order, Now that all checks have passed, the application inserts a new order into the orders table.
            cur.execute(
                """
                INSERT INTO orders (customer_id, warehouse_id, status, total_amount)
                VALUES (%s, %s, 'placed', %s)
                RETURNING order_id
                """,
                (request.customer_id, request.warehouse_id, total),
            )
            order_id = cur.fetchone()["order_id"]

#12. Insert the products into order_items
            for product_id in product_ids:
                quantity = wanted[product_id]

#Saves each purchased product in the order_items table.
#Remember the difference: orders: Information about the complete order.
# order_items: Products included in that order.
                cur.execute(
                    """
                    INSERT INTO order_items (order_id, product_id, quantity, unit_price)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (order_id, product_id, quantity, products[product_id]["unit_price"]),
                )

                # 6. Remove the stock. "quantity >= %s" is a safety net.
                #This updates the inventory after the purchase.
                cur.execute(
                    """
                    UPDATE inventory
                    SET quantity = quantity - %s, updated_at = now()
                    WHERE warehouse_id = %s AND product_id = %s AND quantity >= %s
                    """,
                    (quantity, request.warehouse_id, product_id, quantity),
                )
                if cur.rowcount != 1:
                    raise OutOfStockError(
                        f"Not enough stock for {products[product_id]['sku']}")

#14. Record the stock movement,This records the inventory change in the stock_movements table.
                cur.execute(
                    """
                    INSERT INTO stock_movements
                        (warehouse_id, product_id, quantity_change, reason, order_id)
                    VALUES (%s, %s, %s, 'sale', %s)
                    """,
                    (request.warehouse_id, product_id, -quantity, order_id),
                )
#15. Load the completed order
            response = _load_order(cur, order_id)

#16. Mark the response as not replayed
#This tells us that this is a newly created order, not a previously saved response returned because of a repeated request.
#For a repeated request, the saved response can be returned with the replay indicator handled by the idempotency logic.
        response["idempotent_replay"] = False
        # 7. Remember the answer for retries with the same key.
        complete_key(conn, request.idempotency_key, response)
        return response

    return run_transaction(work)


# ------------------------------ cancel order -----------------------------

def cancel_order(order_id: UUID) -> dict:
    """Cancel a placed order and put its stock back.

    Naturally idempotent: cancelling an already-cancelled order changes
    nothing and just returns the order (so a client may safely retry).
    """

    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT warehouse_id, status FROM orders WHERE order_id = %s FOR UPDATE",
                (order_id,),
            )
            order = cur.fetchone()
            if order is None:
                raise NotFoundError("Order not found")

            if order["status"] == "cancelled":
                result = _load_order(cur, order_id)
                result["already_cancelled"] = True
                return result

            cur.execute(
                """
                SELECT product_id, quantity
                FROM order_items
                WHERE order_id = %s
                ORDER BY product_id
                """,
                (order_id,),
            )
            items = cur.fetchall()

            # Lock the stock rows in the same sorted order as place_order.
            cur.execute(
                """
                SELECT product_id
                FROM inventory
                WHERE warehouse_id = %s AND product_id = ANY(%s)
                ORDER BY product_id
                FOR UPDATE
                """,
                (order["warehouse_id"], [item["product_id"] for item in items]),
            )

            for item in items:
                cur.execute(
                    """
                    UPDATE inventory
                    SET quantity = quantity + %s, updated_at = now()
                    WHERE warehouse_id = %s AND product_id = %s
                    """,
                    (item["quantity"], order["warehouse_id"], item["product_id"]),
                )
                cur.execute(
                    """
                    INSERT INTO stock_movements
                        (warehouse_id, product_id, quantity_change, reason, order_id)
                    VALUES (%s, %s, %s, 'order_cancel', %s)
                    """,
                    (order["warehouse_id"], item["product_id"], item["quantity"], order_id),
                )

            cur.execute(
                """
                UPDATE orders
                SET status = 'cancelled', updated_at = now()
                WHERE order_id = %s
                """,
                (order_id,),
            )

            result = _load_order(cur, order_id)
            result["already_cancelled"] = False
            return result

    return run_transaction(work)


# ------------------------------ read orders ------------------------------

def get_order(order_id: UUID) -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            order = _load_order(cur, order_id)
        if order is None:
            raise NotFoundError("Order not found")
        return order

    return run_transaction(work)


def list_customer_orders(customer_id: UUID, limit: int) -> list[dict]:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT 1 FROM customers WHERE customer_id = %s", (customer_id,))
            if cur.fetchone() is None:
                raise NotFoundError("Customer not found")
            cur.execute(
                """
                SELECT order_id, warehouse_id, status, total_amount, created_at
                FROM orders
                WHERE customer_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (customer_id, limit),
            )
            return [row_to_dict(row) for row in cur.fetchall()]

    return run_transaction(work)