# Database Design: Commercial Store Inventory System

Database: CockroachDB v23.1 · Files: `db/schema.sql`, `db/seed.sql`, `db/verify.sql`, `docs/erd.mmd`, `docs/erd.png`

## 1. Overview

A store chain sells products from several warehouses (branches). The system:

- keeps the stock of every product in every warehouse,
- takes customer orders, removing stock without ever overselling,
- records goods received (restock) and stock moved between warehouses,
- keeps a full, append-only history of every stock change.

| Table | Purpose |
|---|---|
| `warehouses` | Stores / storage locations |
| `products` | The catalogue (SKU, name, category, price) |
| `customers` | People who place orders |
| `inventory` | Units of each product in each warehouse (one row per pair) |
| `orders` | A customer purchase, shipped from one warehouse |
| `order_items` | The lines of an order (product, quantity, price at order time) |
| `stock_movements` | Append-only log of every stock change (the audit trail) |
| `idempotency_keys` | Remembers processed requests, so a retry never repeats the work |

## 2. Tables and columns

### warehouses
| Column | Type | Notes |
|---|---|---|
| `warehouse_id` | UUID PK, `gen_random_uuid()` | |
| `code` | STRING, UNIQUE | short readable code, e.g. `ALX-01` |
| `name`, `city` | STRING | not blank |
| `status` | STRING | `active` or `closed`; closed warehouses cannot sell or receive stock |
| `created_at` | TIMESTAMPTZ | |

### products
| Column | Type | Notes |
|---|---|---|
| `product_id` | UUID PK | |
| `sku` | STRING, UNIQUE | stock keeping unit |
| `name`, `category` | STRING | `category` is indexed for filtering |
| `unit_price` | DECIMAL(12,2), ≥ 0 | DECIMAL, never FLOAT, so money is exact |
| `status` | STRING | `active` or `discontinued` (discontinued products cannot be ordered) |
| `created_at`, `updated_at` | TIMESTAMPTZ | |

### customers
`customer_id` UUID PK · `full_name` · `email` UNIQUE (must contain `@`) · `phone` nullable · `created_at`.

### inventory
| Column | Type | Notes |
|---|---|---|
| `warehouse_id` | UUID, PK part 1, FK → warehouses | |
| `product_id` | UUID, PK part 2, FK → products | |
| `quantity` | INT8, **CHECK ≥ 0** | stock can never go negative |
| `reorder_level` | INT8, ≥ 0 | "low stock" when `quantity <= reorder_level` |
| `updated_at` | TIMESTAMPTZ | |

### orders / order_items
`orders`: `order_id` UUID PK · `customer_id` FK · `warehouse_id` FK · `status` (`placed`, `cancelled`) · `total_amount` DECIMAL(14,2) ≥ 0 · timestamps.

`order_items`: PK `(order_id, product_id)` · `quantity` > 0 · `unit_price` (copied from `products` at order time, so later price changes do not change old orders).

### stock_movements
| Column | Type | Notes |
|---|---|---|
| `movement_id` | UUID PK | |
| `warehouse_id`, `product_id` | UUID, composite FK → `inventory` | a movement always belongs to an existing stock row |
| `quantity_change` | INT8, ≠ 0 | + adds stock, − removes stock |
| `reason` | STRING | `initial`, `restock`, `sale`, `order_cancel`, `transfer_out`, `transfer_in`, `adjustment` |
| `order_id` | UUID FK, nullable | required for `sale` / `order_cancel`, forbidden otherwise (CHECK) |
| `note`, `created_at` | | |

Rows are only ever inserted. **Invariant:** for every inventory row,
`quantity = SUM(stock_movements.quantity_change)`. `db/verify.sql` and
`GET /reports/consistency` check it.

### idempotency_keys
| Column | Type | Notes |
|---|---|---|
| `idempotency_key` | STRING PK | chosen by the client, one per logical request |
| `operation` | STRING | `place_order`, `restock`, `stock_transfer` |
| `request_hash` | STRING | SHA-256 of the request body, detects a key re-used for another request |
| `status` | STRING | `in_progress` → `completed` (in the same transaction) |
| `response_body` | JSONB | the saved answer, replayed on retries |
| `created_at`, `expires_at` | TIMESTAMPTZ | `expires_at` = now + 24 h |

The table uses CockroachDB **row-level TTL** (`ttl_expiration_expression = 'expires_at'`).
Expired keys are deleted automatically by a background job. No cleanup code and no timestamp index are needed.

## 3. Relationships

| Relationship | Cardinality | FK |
|---|---|---|
| warehouses → inventory | 1 : N | `inventory.warehouse_id` |
| products → inventory | 1 : N | `inventory.product_id` |
| inventory → stock_movements | 1 : N | `(warehouse_id, product_id)` |
| customers → orders | 1 : N | `orders.customer_id` |
| warehouses → orders | 1 : N | `orders.warehouse_id` |
| orders → order_items | 1 : 1..N | `order_items.order_id` |
| products → order_items | 1 : N | `order_items.product_id` |
| orders → stock_movements | 0..1 : N | `stock_movements.order_id` |

`inventory` resolves the many-to-many between warehouses and products. `order_items`
resolves the many-to-many between orders and products. All FKs are `ON DELETE RESTRICT`:
history is never deleted (use `status` instead).

## 4. Constraints (the database's own safety net)

| Constraint | Rule |
|---|---|
| `inventory_quantity_non_negative` | stock ≥ 0, so overselling is impossible even with buggy code |
| `order_items_quantity_positive`, `stock_movements_change_not_zero` | no empty lines or movements |
| `products_price_non_negative`, `orders_total_non_negative` | no negative money |
| `stock_movements_order_reason` | `order_id` set ⇔ reason is `sale` / `order_cancel` |
| `*_status_valid`, `*_reason_valid`, `idempotency_keys_operation_valid` | only known values |
| UNIQUE `sku`, `code`, `email`, `idempotency_key` | no duplicates, even for inserts running at the same time on different nodes |
| `idempotency_keys_completed_has_response` | a completed key always has a saved response |

Rules the application checks (they need data from several tables): the warehouse is
active, the products are active, there is enough stock, and the price is taken from `products`.

## 5. Indexes

| Index | Purpose |
|---|---|
| PKs and UNIQUE constraints | lookups by id, SKU, code, email, key |
| `products_category_idx (category)` | `GET /products?category=` |
| `inventory_product_idx (product_id)` | "stock of this product in all warehouses"; FK support |
| `orders_customer_idx (customer_id, created_at DESC)` | a customer's latest orders |
| `orders_warehouse_idx`, `order_items_product_idx`, `stock_movements_order_idx` | FK checks |
| `stock_movements_item_idx (warehouse_id, product_id, created_at DESC)` | history of one stock row; composite-FK support |

No index **starts** with a timestamp. A timestamp-first index puts every new write at the
end of the index, in one range on one node (a hotspot). `created_at` only appears after a
well-spread column. Every index also costs a write per insert, so we keep only the ones the API uses.

## 6. Distributed design decisions

CockroachDB splits each table (and each index) into **ranges** ordered by key. Every range has
3 replicas (Raft, replication factor 3). One replica is the **leaseholder**, which serves reads
and coordinates writes. Ranges and leases are spread over the nodes automatically.

**Random UUID primary keys.** A sequential key (SERIAL / counter) makes every insert go to the
last range, so one node takes all new writes. `gen_random_uuid()` spreads inserts across the
key space and therefore across ranges and nodes. Readable values (`sku`, warehouse `code`) are
separate UNIQUE columns.

**Composite key on inventory `(warehouse_id, product_id)`.** All stock of one warehouse is stored
together (one range scan for `GET /warehouses/{id}/inventory`). Different warehouses can live in
different ranges with different leaseholders. `db/split_ranges.sql` shows this with one range per
seeded warehouse.

**Short transactions.** An order touches only its own stock rows (one per line) and inserts a few
new rows with random keys. Two orders conflict only if they buy the **same product from the same
warehouse**.

**The real hotspot: popular products.** A best-selling product in one warehouse is a single row,
and every sale updates it. No key design removes that, because the row really is shared. We handle
it with `SELECT ... FOR UPDATE` (waiters queue instead of aborting), automatic retries, and
short transactions. A larger system could split very hot stock into several "buckets" per
warehouse. That is not needed at this scale.

**Load across nodes.** HAProxy round-robins connections, so every node acts as a SQL gateway.
CockroachDB moves leases and replicas to balance load. How even it is depends on the workload and
data size, so it is measured in the load test (README section 6), not assumed.

## 7. Concurrency control

All transactions run at **SERIALIZABLE** isolation. When transactions conflict, CockroachDB
aborts one with **SQLSTATE 40001** and the client must re-run the whole transaction.
`app/retry.py` does this automatically, with exponential backoff and jitter.

**Lock ordering.** Every transaction that locks several inventory rows locks them in sorted
`(warehouse_id, product_id)` order. Orders and cancellations sort by `product_id` inside one
warehouse. Transfers sort by `warehouse_id` for one product. Because everyone locks in the same
global order, two transactions never wait for each other in a cycle.

**Example: two customers want the last unit.** Both lock the same inventory row. The first
commits and the stock becomes 0. The second then reads 0 and gets **409 Out of stock**. Or it
gets 40001, is retried, and then reads 0. `CHECK (quantity >= 0)` makes a negative stock
impossible either way. `stress_tests/concurrent_orders.py` demonstrates this.

## 8. Idempotency (no duplicate effects)

1. The client generates a key for every new logical request (e.g. a UUID) and re-sends **the same key** on every retry.
2. Inside the transaction, the first statement is `INSERT INTO idempotency_keys ... ON CONFLICT DO NOTHING`.
   - Inserted: this is a new request, so the work is done.
   - Key exists with status `completed` and the same hash: the saved response is returned (HTTP 200, `idempotent_replay: true`).
   - Key exists with a different hash: 422 (key re-used for another request).
3. At the end of the transaction the key becomes `completed` with the response JSON.
4. The key and the stock change commit together, or neither does.

Two copies arriving at the same time: the second `INSERT` waits for the first transaction's
write intent, or gets 40001 and is retried. Then it sees the committed key and replays it.
`stress_tests/idempotency_test.py` sends the same order 20 times at once: exactly 1 order is
created.

**Retry vs idempotency.** These are two separate layers. The *transaction retry loop* handles
database conflicts and lost connections inside one HTTP request. The *idempotency key* handles
the client re-sending a request. That includes the ambiguous case where a node dies during
COMMIT (`40003` or a lost connection): the retry either replays the saved result or does the
work for the first time, and never does it twice.

## 9. Place-order transaction step by step

1. `INSERT` idempotency key (or return the saved response).
2. Check that the customer exists, the warehouse is active, and all products are active (prices are read here).
3. `SELECT quantity FROM inventory WHERE warehouse_id = ? AND product_id = ANY(?) ORDER BY product_id FOR UPDATE`.
4. If any line has `available < requested`, raise 409 (everything rolls back).
5. `INSERT` the order with the total computed from database prices.
6. For each line: `INSERT order_items`, `UPDATE inventory SET quantity = quantity - n WHERE ... AND quantity >= n`, `INSERT stock_movements (reason 'sale')`.
7. `UPDATE idempotency_keys SET status='completed', response_body=...`.
8. `COMMIT`. On 40001 or a lost connection, repeat from step 1.

## 10. Verification

- `db/verify.sql`: three queries that must return 0 rows (stock = history, order totals = lines, no empty orders).
- `GET /reports/consistency`: the same checks through the API. Every stress test calls it at the end.
- `tests/test_retry.py`: unit tests for which errors are retried and which are not.
