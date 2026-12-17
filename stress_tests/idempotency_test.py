"""
Stress test 3 - idempotent sends.

A client sends the SAME order (same idempotency_key) 20 times at once,
like a client that retries because it never got an answer.

Expected:
  * every response contains the SAME order_id
  * exactly one response is the original (201, idempotent_replay=false);
    the others are replays (200, idempotent_replay=true)
  * stock goes down only ONCE (by 3 units, not 60)
  * the same key with a DIFFERENT body is rejected with 422

Run:  python stress_tests/idempotency_test.py
"""

from concurrent.futures import ThreadPoolExecutor

import requests

from common import (BASE_URL, CUSTOMER_1, TIMEOUT, WAREHOUSE_CAI, check_consistency,
                    create_test_product, new_key, print_result, restock, stock_of,
                    wait_for_api)

COPIES = 20
QUANTITY = 3


def main():
    wait_for_api()
    product_id = create_test_product("IDEMP")
    restock(WAREHOUSE_CAI, product_id, 100)
    before = stock_of(product_id, WAREHOUSE_CAI)

    key = new_key("same-order")
    body = {"customer_id": CUSTOMER_1, "warehouse_id": WAREHOUSE_CAI,
            "items": [{"product_id": product_id, "quantity": QUANTITY}],
            "idempotency_key": key}

    def send(_):
        return requests.post(f"{BASE_URL}/orders", json=body, timeout=TIMEOUT)

    print(f"Sending the same order {COPIES} times at once (key {key}) ...")
    with ThreadPoolExecutor(max_workers=COPIES) as pool:
        responses = list(pool.map(send, range(COPIES)))

    codes = [r.status_code for r in responses]
    ok = [r.json() for r in responses if r.status_code in (200, 201)]
    order_ids = {o["order_id"] for o in ok}
    originals = [o for o in ok if not o["idempotent_replay"]]
    after = stock_of(product_id, WAREHOUSE_CAI)

    print(f"  status codes  : 201 x{codes.count(201)}, 200 x{codes.count(200)}, "
          f"other {[c for c in codes if c not in (200, 201)]}")
    print(f"  unique orders : {len(order_ids)}")
    print(f"  stock         : {before} -> {after} (expected {before - QUANTITY})")

    # Same key, different request -> must be rejected.
    changed = dict(body, items=[{"product_id": product_id, "quantity": QUANTITY + 1}])
    reuse = requests.post(f"{BASE_URL}/orders", json=changed, timeout=TIMEOUT)
    print(f"  same key, different body -> HTTP {reuse.status_code}")

    passed = (
        len(ok) == COPIES
        and len(order_ids) == 1
        and len(originals) == 1
        and codes.count(201) == 1
        and after == before - QUANTITY
        and reuse.status_code == 422
    )
    print_result(passed and check_consistency())


if __name__ == "__main__":
    main()
