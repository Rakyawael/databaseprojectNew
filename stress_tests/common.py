"""
common.py - small helpers shared by the stress-test scripts.

The scripts talk to the running API over HTTP (like a real client).
Start the cluster and the API first (see README.md), then run e.g.:
    python stress_tests/concurrent_orders.py
"""

import os
import time
import uuid

import requests

BASE_URL = os.getenv("API_URL", "http://127.0.0.1:8000")

# Fixed ids from db/seed.sql
WAREHOUSE_ALX = "a0000000-0000-4000-8000-000000000001"
WAREHOUSE_CAI = "a0000000-0000-4000-8000-000000000002"
WAREHOUSE_GIZ = "a0000000-0000-4000-8000-000000000003"
CUSTOMER_1 = "c0000000-0000-4000-8000-000000000001"

# One HTTP session per thread is not required for requests.post, so we
# keep it simple and call requests.* directly.
TIMEOUT = 60


def new_key(prefix: str = "key") -> str:
    """A fresh idempotency key: one per NEW logical request."""
    return f"{prefix}-{uuid.uuid4()}"


def create_test_product(label: str, price: str = "10.00") -> str:
    """Create a brand-new product so each test starts from a known state."""
    sku = f"TEST-{label}-{uuid.uuid4().hex[:8]}".upper()
    response = requests.post(
        f"{BASE_URL}/products",
        json={"sku": sku, "name": f"Test product {label}", "category": "test",
              "unit_price": price},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()["product_id"]


def restock(warehouse_id: str, product_id: str, quantity: int) -> dict:
    response = requests.post(
        f"{BASE_URL}/inventory/restock",
        json={"warehouse_id": warehouse_id, "product_id": product_id,
              "quantity": quantity, "idempotency_key": new_key("restock")},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def stock_of(product_id: str, warehouse_id: str) -> int:
    response = requests.get(f"{BASE_URL}/products/{product_id}/stock", timeout=TIMEOUT)
    response.raise_for_status()
    for row in response.json()["warehouses"]:
        if row["warehouse_id"] == warehouse_id:
            return row["quantity"]
    return 0


def check_consistency() -> bool:
    """Ask the API to compare every stock row with its movement history."""
    report = requests.get(f"{BASE_URL}/reports/consistency", timeout=TIMEOUT).json()
    print("Consistency report:", "OK" if report["consistent"] else "PROBLEM FOUND")
    if not report["consistent"]:
        print(report)
    return report["consistent"]


def wait_for_api(seconds: int = 30) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if requests.get(f"{BASE_URL}/health/db", timeout=5).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise SystemExit(f"API not reachable at {BASE_URL}. Start it first (see README.md).")


def print_result(passed: bool) -> None:
    print("\nTEST PASSED" if passed else "\nTEST FAILED")
    raise SystemExit(0 if passed else 1)
