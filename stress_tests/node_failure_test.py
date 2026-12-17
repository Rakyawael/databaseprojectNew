"""
Stress test 4 - take a node down while the app is running.

What it does:
  * creates a test product with plenty of stock
  * runs THREADS workers that keep placing orders (1 unit each) for
    DURATION seconds, while a monitor prints, every second, how many
    orders succeeded and which CockroachDB node answered /health/db
  * optionally stops a node in the middle (docker compose stop roach2)
    and starts it again later

Client behaviour (this is how a real client should behave):
  every order has ONE idempotency key. If the API answers 5xx or the HTTP
  call fails, the client sends the SAME request with the SAME key again.
  So even if a node died right after COMMIT, the order is never created
  twice.

Expected result:
  * the app keeps working while the node is down (maybe a short dip)
  * every order eventually succeeds (0 lost requests)
  * stock removed == number of unique orders  (no duplicates)
  * consistency report OK

Run from the project folder (where docker-compose.yml is):
  python stress_tests/node_failure_test.py --stop-node roach2 --stop-at 15 --start-at 40
or without --stop-node and stop a node yourself in another terminal:
  docker compose stop roach2      (later: docker compose start roach2)
"""

import argparse
import subprocess
import threading
import time
from collections import Counter

import requests

from common import (BASE_URL, CUSTOMER_1, WAREHOUSE_GIZ, check_consistency,
                    create_test_product, new_key, print_result, restock, stock_of,
                    wait_for_api)

lock = threading.Lock()
stats = Counter()            # totals
per_second = Counter()       # orders that succeeded in the current second
node_hits = Counter()        # gateway node id -> times seen
order_ids = set()
stop_event = threading.Event()


def place_order_with_client_retry(product_id: str) -> None:
    """Place one order; on failure retry with the SAME idempotency key."""
    body = {"customer_id": CUSTOMER_1, "warehouse_id": WAREHOUSE_GIZ,
            "items": [{"product_id": product_id, "quantity": 1}],
            "idempotency_key": new_key("nodefail")}
    for attempt in range(1, 31):
        try:
            response = requests.post(f"{BASE_URL}/orders", json=body, timeout=30)
            if response.status_code in (200, 201):
                with lock:
                    order_ids.add(response.json()["order_id"])
                    stats["orders_ok"] += 1
                    per_second["ok"] += 1
                    if response.status_code == 200:
                        stats["replays"] += 1   # it had committed before; no duplicate
                return
            if response.status_code < 500:
                with lock:
                    stats[f"http_{response.status_code}"] += 1
                return  # a real business error; retrying would not help
            with lock:
                stats["client_retries"] += 1
                per_second["errors"] += 1
        except requests.RequestException:
            with lock:
                stats["client_retries"] += 1
                per_second["errors"] += 1
        time.sleep(min(2.0, 0.1 * attempt))
    with lock:
        stats["lost_requests"] += 1


def worker(product_id: str) -> None:
    while not stop_event.is_set():
        place_order_with_client_retry(product_id)


def monitor(start: float) -> None:
    while not stop_event.is_set():
        time.sleep(1)
        node = "-"
        try:
            info = requests.get(f"{BASE_URL}/health/db", timeout=5)
            if info.status_code == 200:
                node = info.json().get("gateway_node_id")
                with lock:
                    node_hits[node] += 1
            else:
                node = f"HTTP {info.status_code}"
        except requests.RequestException:
            node = "unreachable"
        with lock:
            ok, errors = per_second["ok"], per_second["errors"]
            per_second.clear()
        print(f"t={time.time() - start:5.1f}s  orders/s={ok:4d}  "
              f"failed attempts/s={errors:3d}  /health/db answered by node {node}")


def docker_compose(action: str, node: str) -> None:
    print(f"\n>>> docker compose {action} {node}\n")
    subprocess.run(["docker", "compose", action, node], check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--duration", type=int, default=60, help="seconds to run")
    parser.add_argument("--threads", type=int, default=8, help="parallel clients")
    parser.add_argument("--stop-node", help="docker compose service to stop, e.g. roach2")
    parser.add_argument("--stop-at", type=int, default=15, help="second at which to stop it")
    parser.add_argument("--start-at", type=int, default=40, help="second at which to start it again")
    args = parser.parse_args()

    wait_for_api()
    product_id = create_test_product("NODEFAIL")
    restock(WAREHOUSE_GIZ, product_id, 1_000_000)
    before = stock_of(product_id, WAREHOUSE_GIZ)
    print(f"Test product {product_id}: {before} units. Running {args.threads} clients "
          f"for {args.duration}s ...\n")

    start = time.time()
    threads = [threading.Thread(target=worker, args=(product_id,), daemon=True)
               for _ in range(args.threads)]
    threads.append(threading.Thread(target=monitor, args=(start,), daemon=True))
    for t in threads:
        t.start()

    stopped = started = False
    while time.time() - start < args.duration:
        elapsed = time.time() - start
        if args.stop_node and not stopped and elapsed >= args.stop_at:
            docker_compose("stop", args.stop_node)
            stopped = True
        if args.stop_node and stopped and not started and elapsed >= args.start_at:
            docker_compose("start", args.stop_node)
            started = True
        time.sleep(0.2)

    stop_event.set()
    for t in threads:
        t.join(timeout=90)

    after = stock_of(product_id, WAREHOUSE_GIZ)
    removed = before - after
    print("\n================ SUMMARY ================")
    print(f"orders succeeded        : {stats['orders_ok']}")
    print(f"unique order ids        : {len(order_ids)}")
    print(f"stock removed           : {removed}")
    print(f"client retries (5xx/net): {stats['client_retries']}")
    print(f"replayed by idempotency : {stats['replays']}")
    print(f"lost requests           : {stats['lost_requests']}")
    print(f"/health/db node hits    : {dict(node_hits)}")
    other = {k: v for k, v in stats.items() if k.startswith("http_")}
    if other:
        print(f"unexpected 4xx          : {other}")

    passed = (
        stats["orders_ok"] > 0
        and stats["lost_requests"] == 0
        and len(order_ids) == removed       # no duplicate and no lost stock change
        and not other
    )
    print_result(passed and check_consistency())


if __name__ == "__main__":
    main()
