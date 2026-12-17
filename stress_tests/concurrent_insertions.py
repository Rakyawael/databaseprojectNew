"""
Stress test 1 - many insertions at the same time.

Part A: 100 different products are created in parallel (30 threads).
        Expected: all 100 succeed and get 100 different ids.
        Random UUID primary keys spread these inserts over many ranges
        (and so over all nodes) instead of one "hot" range.

Part B: 20 threads try to create the SAME SKU at the same moment.
        Expected: exactly 1 succeeds (201), the other 19 get 409 Conflict.
        The UNIQUE constraint protects us even though the requests may run
        on different nodes.

Run:  python stress_tests/concurrent_insertions.py
"""

import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

from common import BASE_URL, TIMEOUT, check_consistency, print_result, wait_for_api

NUMBER_OF_PRODUCTS = 100
SAME_SKU_ATTEMPTS = 20


def create_product(sku: str) -> requests.Response:
    return requests.post(
        f"{BASE_URL}/products",
        json={"sku": sku, "name": f"Concurrent product {sku}", "category": "test",
              "unit_price": "25.50"},
        timeout=TIMEOUT,
    )


def main():
    wait_for_api()
    run_id = uuid.uuid4().hex[:6].upper()

    # ---------------- Part A: different products ----------------
    skus = [f"INS-{run_id}-{i:04d}" for i in range(NUMBER_OF_PRODUCTS)]
    print(f"Part A: creating {NUMBER_OF_PRODUCTS} products in parallel ...")
    with ThreadPoolExecutor(max_workers=30) as pool:
        responses = list(pool.map(create_product, skus))

    created = [r.json() for r in responses if r.status_code == 201]
    ids = {p["product_id"] for p in created}
    print(f"  created: {len(created)}  unique ids: {len(ids)}  "
          f"other status codes: {[r.status_code for r in responses if r.status_code != 201]}")
    part_a = len(created) == NUMBER_OF_PRODUCTS and len(ids) == NUMBER_OF_PRODUCTS

    # ---------------- Part B: the same SKU many times ----------------
    same_sku = f"DUP-{run_id}"
    print(f"\nPart B: {SAME_SKU_ATTEMPTS} threads create the SAME sku {same_sku} ...")
    with ThreadPoolExecutor(max_workers=SAME_SKU_ATTEMPTS) as pool:
        responses = list(pool.map(create_product, [same_sku] * SAME_SKU_ATTEMPTS))

    codes = [r.status_code for r in responses]
    print(f"  201 Created: {codes.count(201)}   409 Conflict: {codes.count(409)}   "
          f"other: {[c for c in codes if c not in (201, 409)]}")
    part_b = codes.count(201) == 1 and codes.count(409) == SAME_SKU_ATTEMPTS - 1

    print_result(part_a and part_b and check_consistency())


if __name__ == "__main__":
    main()
