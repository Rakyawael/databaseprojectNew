# Distributed Store Inventory System (CockroachDB)

Course: Distributed Database Systems, Alexandria University, Fall 2026
Topic: **2. Commercial store inventory system**
Stack: CockroachDB v23.1 (3 nodes) · HAProxy · Python 3.11+ · FastAPI · psycopg 3

A REST API for a store chain. It tracks products in several warehouses,
takes customer orders, restocks, and moves stock between warehouses. It
runs on a 3-node CockroachDB cluster and keeps working when a node goes down.

| Requirement from the brief | Where it is |
|---|---|
| Schema suited to a distributed DB | `db/schema.sql`, explained in `docs/database_design.md` |
| ERD | `docs/erd.png` (source `docs/erd.mmd`) |
| 2–4 nodes | `docker-compose.yml` (roach1, roach2, roach3 + HAProxy) |
| Retry on failed serialization | `app/retry.py` (SQLSTATE 40001, plus 40003 / 40P01 / 57P0x) |
| Idempotent sends | `app/idempotency.py` + `idempotency_keys` table |
| Connection failover | HAProxy health checks + pool checks + retry on lost connection (`app/database.py`, `app/retry.py`) |
| Load test, all nodes used | `locustfile.py`, `db/split_ranges.sql`, section 6 below |
| Stress test: take a node down | `stress_tests/node_failure_test.py` |
| Stress test: many inserts at once | `stress_tests/concurrent_insertions.py`, `stress_tests/concurrent_orders.py` |

---

## 1. Project layout

```
store-inventory-system/
├── docker-compose.yml        3 CockroachDB nodes + HAProxy + init/migrate jobs
├── haproxy/haproxy.cfg       load balancer + health checks (the ONE endpoint, port 26257)
├── db/
│   ├── schema.sql            8 tables
│   ├── seed.sql              3 warehouses, 8 products, 4 customers, 2 orders
│   ├── verify.sql            consistency checks (all must return 0 rows)
│   └── split_ranges.sql      optional: pre-split tables to spread leaseholders
├── app/
│   ├── main.py               FastAPI app + error → HTTP status mapping
│   ├── database.py           connection pool (failover layer 2)
│   ├── retry.py              transaction retry (40001, lost connection ...)
│   ├── idempotency.py        idempotent requests
│   ├── schemas.py            request validation (pydantic)
│   ├── errors.py, utils.py
│   ├── services/             the SQL transactions
│   └── routes/               the HTTP endpoints
├── tests/test_retry.py       unit tests (no database needed)
├── stress_tests/             concurrency, idempotency and node-failure tests
├── locustfile.py             load test
└── docs/                     design document, ERD, cluster guide
```

## 2. Start the cluster

You need Docker Desktop running.

```bash
docker compose up -d
docker compose logs -f init migrate      # wait for "schema + seed loaded", then Ctrl+C
docker compose exec roach1 cockroach node status --insecure --host=roach1
```

The last command should list **3 nodes**, all with `is_available = true` and `is_live = true`.

- DB Console (Admin UI): http://localhost:8080
- HAProxy stats: http://localhost:8404

Optional (better load spread, see section 6):

```bash
docker compose exec roach1 cockroach sql --insecure --host=roach1 -f /db/split_ranges.sql
```

## 3. Start the API

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                    # Windows: copy .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000/docs. Every endpoint can be tried there.
Check http://localhost:8000/health/db: it shows which node answered (`gateway_node_id`).

## 4. API summary

| Method | Path | What it does |
|---|---|---|
| GET | `/health`, `/health/db` | API alive? database reachable, which node answered |
| POST / GET | `/warehouses` | create / list warehouses |
| GET | `/warehouses/{id}/inventory` | all stock in one warehouse |
| POST / GET | `/products` | create / list products (`?category=&limit=&offset=`) |
| GET | `/products/{id}`, `/products/{id}/stock` | product, and its stock in every warehouse |
| POST / GET | `/customers`, `/customers/{id}` | create / read customers |
| GET | `/customers/{id}/orders` | a customer's orders |
| POST | `/inventory/restock` | add stock (**idempotency_key required**) |
| POST | `/inventory/transfer` | move stock between warehouses (**idempotency_key required**) |
| GET | `/inventory/low-stock` | rows at or below their reorder level |
| POST | `/orders` | place an order (**idempotency_key required**) |
| GET | `/orders/{id}` | read an order |
| POST | `/orders/{id}/cancel` | cancel and return the stock (safe to repeat) |
| GET | `/reports/consistency` | proof that stock = sum of its history |

Example order (seeded ids):

```bash
curl -X POST http://localhost:8000/orders -H "Content-Type: application/json" -d '{
  "customer_id": "c0000000-0000-4000-8000-000000000001",
  "warehouse_id": "a0000000-0000-4000-8000-000000000001",
  "items": [{"product_id": "b0000000-0000-4000-8000-000000000002", "quantity": 2}],
  "idempotency_key": "my-first-order-0001"
}'
```

Send the same command again: you get **200** with `"idempotent_replay": true` and the same `order_id`. Nothing is sold twice.

Status codes: `201` created · `200` replay of an earlier request · `404` not found ·
`409` out of stock or duplicate SKU/email/code · `422` invalid input or idempotency key re-used with a different body · `503` database unreachable (retry with the same key).

## 5. Tests

**Unit tests** (no database needed):

```bash
python -m pytest -v
```

**Stress tests.** Cluster and API must be running:

```bash
python stress_tests/concurrent_insertions.py   # 100 parallel inserts + 20x the same SKU
python stress_tests/concurrent_orders.py       # 60 buyers, 25 units -> exactly 25 sold, stock 0
python stress_tests/idempotency_test.py        # same order sent 20x at once -> 1 order
python stress_tests/node_failure_test.py --stop-node roach2 --stop-at 15 --start-at 40
```

Each script prints `TEST PASSED` or `TEST FAILED`, then calls `/reports/consistency`.
The node-failure test prints one line per second, so you can show that orders
keep succeeding while `roach2` is down. Watch http://localhost:8404 during the test:
`roach2` turns red, then green again.

Check the data directly at any time (all queries must return 0 rows):

```bash
docker compose exec roach1 cockroach sql --insecure --host=roach1 -f /db/verify.sql
```

## 6. Load test and node utilisation

```bash
locust -f locustfile.py --host http://127.0.0.1:8000 --headless -u 50 -r 5 -t 2m --html locust_report.html
```

The test mixes reads with orders, restocks and transfers on random products and
warehouses. At the end it prints which node answered `/health/db` (you should see 1, 2 and 3).

To show that all nodes are working, take screenshots while it runs:

1. **DB Console → Metrics → SQL**: "SQL Statements" / "SQL Queries Per Second" broken down per node. All 3 lines should be above zero. HAProxy round-robin spreads the connections, so every node acts as a SQL gateway.
2. **DB Console → Metrics → Hardware**: CPU per node.
3. **Leaseholders per node** (which node serves each range):
   `docker compose exec roach1 cockroach node status --ranges --insecure --host=roach1`.
   Run `db/split_ranges.sql` first, so even this small dataset has several ranges to spread.
4. **HAProxy stats** (http://localhost:8404): sessions per server.

## 7. How the failure handling works (short version)

1. **Serialization retries.** CockroachDB runs every transaction as SERIALIZABLE. On a conflict it returns `40001`. `run_transaction()` then runs the whole transaction again with exponential backoff and jitter (up to 12 attempts). Locking rows in a fixed order (`SELECT ... FOR UPDATE ... ORDER BY`) keeps conflicts rare.
2. **Idempotent sends.** Every stock-changing request carries an `idempotency_key`. The key row is written in the same transaction as the stock change. A repeated key returns the saved response, and a key re-used with a different body is rejected (422).
3. **Connection failover.**
   - HAProxy removes a dead or draining node within about 4 s and retries a failed connect on another node (`option redispatch`).
   - The pool tests each connection before handing it out.
   - A connection that dies mid-transaction raises an error that `run_transaction()` retries on a fresh connection.
   - `.env` also lists the nodes' own ports, so the app can bypass HAProxy if HAProxy itself is down.
4. **Ambiguous commits.** If a node dies during COMMIT (`40003`, or a lost connection), the app cannot know if the commit happened. Retrying is still safe because of point 2: at worst the retry returns the saved result.

Details are in `docs/database_design.md`. Cluster verification steps are in `docs/cluster_setup.md`.

## 8. Stop / reset

```bash
docker compose down        # stop, keep data
docker compose down -v     # stop and delete all data (fresh start next time)
```
