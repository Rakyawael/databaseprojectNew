"""
Stress test 2 - no overselling under heavy concurrency.

Setup : a new product with exactly STOCK units in one warehouse.
Attack: ORDERS customers (more than STOCK) try to buy 1 unit each,
        all at the same time, each with its own idempotency key.

Expected:
  * exactly STOCK orders succeed (201)
  * the rest get 409 "Not enough stock"
  * the final stock is 0 (never negative)
  * the consistency report is OK (stock == sum of stock movements)

Many of these transactions conflict on the same inventory row, so
CockroachDB aborts some of them with 40001; app/retry.py retries them
automatically. Look at the API log for "Retryable database error" lines.

Run:  python stress_tests/concurrent_orders.py
"""

from concurrent.futures import ThreadPoolExecutor

import requests

from common import (BASE_URL, CUSTOMER_1, TIMEOUT, WAREHOUSE_ALX, check_consistency,
                    create_test_product, new_key, print_result, restock, stock_of,
                    wait_for_api)

STOCK = 25    # units available
ORDERS = 60   # customers trying to buy


def main():                 # the main part of the test
    wait_for_api()          # wait until the app is ready
    product_id = create_test_product("ORDERS")   # make a new product
    restock(WAREHOUSE_ALX, product_id, STOCK)    # add 25 units
    print(f"Product {product_id} has {stock_of(product_id, WAREHOUSE_ALX)} units.")

    def buy_one(_):                 # one customer buying 1 unit
        return requests.post(
            f"{BASE_URL}/orders",
            json={"customer_id": CUSTOMER_1, "warehouse_id": WAREHOUSE_ALX,
                  "items": [{"product_id": product_id, "quantity": 1}],
                  "idempotency_key": new_key("order")},   # unique key per order
            timeout=TIMEOUT,
        )

    print(f"{ORDERS} customers try to buy 1 unit each at the same time ...")
    with ThreadPoolExecutor(max_workers=ORDERS) as pool:     # 60 workers
        responses = list(pool.map(buy_one, range(ORDERS)))   # all buy together

    codes = [r.status_code for r in responses]     # each answer's number
    order_ids = {r.json()["order_id"] for r in responses if r.status_code == 201}
    final_stock = stock_of(product_id, WAREHOUSE_ALX)   # units left

    print(f"  201 Created : {codes.count(201)} (unique orders: {len(order_ids)})")
    print(f"  409 Conflict: {codes.count(409)}")
    print(f"  other       : {[c for c in codes if c not in (201, 409)]}")
    print(f"  final stock : {final_stock}")

    passed = (                                   # all must be true
        codes.count(201) == STOCK                # 25 succeeded
        and len(order_ids) == STOCK              # 25 different orders
        and codes.count(409) == ORDERS - STOCK   # 35 refused
        and final_stock == 0                     # nothing left
    )
    print_result(passed and check_consistency())   # records must add up too


if __name__ == "__main__":   # run main() when this file is started
    main()