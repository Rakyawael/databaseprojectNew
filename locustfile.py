"""
locustfile.py - load test for the inventory API.

It mixes reads and writes like a real store:
  reads : product details, stock per warehouse, warehouse inventory, low stock
  writes: place orders, restock (keeps stock from running out),
          stock transfers between warehouses
All writes use idempotency keys. Every user picks random products and
warehouses, so the load is spread over many rows (and therefore over many
ranges / nodes) instead of one hot row.

Run (API on port 8000):
    locust -f locustfile.py --host http://127.0.0.1:8000
then open http://localhost:8089, e.g. 50 users, spawn rate 5.
Headless, 2 minutes, with an HTML report:
    locust -f locustfile.py --host http://127.0.0.1:8000 --headless -u 50 -r 5 -t 2m --html locust_report.html

While it runs, open the DB Console (http://localhost:8080):
  Metrics > SQL > "SQL Statements" / "Service Latency" per node,
  Metrics > Hardware > CPU per node, and Databases > inventory > ranges.
All 3 nodes should be busy. At the end this file also prints which node
answered the /health/db calls (should be all of 1, 2 and 3).
"""

import random
import uuid
from collections import Counter

from locust import HttpUser, between, events, task

CUSTOMERS = [f"c0000000-0000-4000-8000-{i:012d}" for i in range(1, 5)]
WAREHOUSES = [f"a0000000-0000-4000-8000-{i:012d}" for i in range(1, 4)]
SEED_PRODUCTS = [f"b0000000-0000-4000-8000-{i:012d}" for i in range(1, 9)]

gateway_nodes = Counter()


class StoreUser(HttpUser):
    wait_time = between(0.2, 1.0)

    def on_start(self):
        # Use every product that exists (seed + any created by tests).
        self.products = list(SEED_PRODUCTS)
        response = self.client.get("/products?limit=500", name="/products")
        if response.status_code == 200 and response.json():
            self.products = [p["product_id"] for p in response.json()
                             if p["status"] == "active"]

    # ------------------------------ reads --------------------------------

    @task(6)
    def product_details(self):
        self.client.get(f"/products/{random.choice(self.products)}", name="/products/{id}")

    @task(5)
    def product_stock(self):
        self.client.get(f"/products/{random.choice(self.products)}/stock",
                        name="/products/{id}/stock")

    @task(2)
    def warehouse_inventory(self):
        self.client.get(f"/warehouses/{random.choice(WAREHOUSES)}/inventory",
                        name="/warehouses/{id}/inventory")

    @task(1)
    def low_stock(self):
        self.client.get("/inventory/low-stock?limit=20", name="/inventory/low-stock")

    @task(1)
    def which_node(self):
        with self.client.get("/health/db", name="/health/db", catch_response=True) as r:
            if r.status_code == 200:
                gateway_nodes[r.json().get("gateway_node_id")] += 1
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}")

    # ------------------------------ writes -------------------------------

    @task(4)
    def place_order(self):
        items = [{"product_id": pid, "quantity": random.randint(1, 3)}
                 for pid in random.sample(self.products, k=random.randint(1, 2))]
        body = {"customer_id": random.choice(CUSTOMERS),
                "warehouse_id": random.choice(WAREHOUSES),
                "items": items,
                "idempotency_key": f"locust-order-{uuid.uuid4()}"}
        with self.client.post("/orders", json=body, name="/orders",
                              catch_response=True) as r:
            # 409 = out of stock: a correct business answer, not a failure.
            if r.status_code in (200, 201, 409):
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}: {r.text[:100]}")

    @task(2)
    def restock(self):
        body = {"warehouse_id": random.choice(WAREHOUSES),
                "product_id": random.choice(self.products),
                "quantity": random.randint(5, 30),
                "note": "locust restock",
                "idempotency_key": f"locust-restock-{uuid.uuid4()}"}
        self.client.post("/inventory/restock", json=body, name="/inventory/restock")

    @task(1)
    def transfer(self):
        source, destination = random.sample(WAREHOUSES, k=2)
        body = {"from_warehouse_id": source, "to_warehouse_id": destination,
                "product_id": random.choice(self.products),
                "quantity": random.randint(1, 3),
                "idempotency_key": f"locust-transfer-{uuid.uuid4()}"}
        with self.client.post("/inventory/transfer", json=body,
                              name="/inventory/transfer", catch_response=True) as r:
            if r.status_code in (200, 201, 409):
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}: {r.text[:100]}")


@events.test_stop.add_listener
def print_node_spread(environment, **kwargs):
    print("\n/health/db answered by gateway node id:", dict(gateway_nodes))
    print("(None means the database is not CockroachDB)")
