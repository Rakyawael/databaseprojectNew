# Cluster Setup and Verification

Files: `docker-compose.yml`, `haproxy/haproxy.cfg`. CockroachDB v23.1.28.

## 1. Topology

```
API (FastAPI, port 8000)
   │  one address: localhost:26257  (+ fallback to the nodes' own ports)
   ▼
HAProxy  ── round-robin + health check /health?ready=1 every 2 s
   ├── roach1 (SQL 26258, UI 8080)
   ├── roach2 (SQL 26259, UI 8081)
   └── roach3 (SQL 26260, UI 8082)
        3 replicas of every range (Raft) → survives 1 node down
```

- `init` initialises the cluster once (and keeps trying until roach1 answers).
- `migrate` waits until SQL works, then loads `db/schema.sql` and `db/seed.sql`. Both are safe to run again.
- Each node is limited to 256 MiB cache + 256 MiB SQL memory, so 3 nodes fit in Docker Desktop's default memory.

## 2. Start and prove the cluster is one distributed database

```bash
docker compose up -d
docker compose logs -f init migrate                      # wait for "schema + seed loaded"
docker compose exec roach1 cockroach node status --insecure --host=roach1
```

The output should have 3 rows with `is_available=true` and `is_live=true`. Take a screenshot of
the DB Console overview at http://localhost:8080 showing 3 live nodes.

```bash
# tables exist
docker compose exec roach1 cockroach sql --insecure --host=roach1 -e "SHOW TABLES FROM inventory;"
# the same data can be read from a DIFFERENT node (replication)
docker compose exec roach2 cockroach sql --insecure --host=roach2 -e "SELECT count(*) FROM inventory.inventory;"
# ranges and the nodes holding their replicas
docker compose exec roach1 cockroach sql --insecure --host=roach1 -e "SHOW RANGES FROM TABLE inventory.inventory;"
```

## 3. Node failure (cluster level)

```bash
docker compose stop roach2
docker compose exec roach1 cockroach node status --insecure --host=roach1   # roach2: is_live=false
docker compose exec roach1 cockroach sql --insecure --host=roach3 -e "SELECT count(*) FROM inventory.orders;"
```

HAProxy stats (http://localhost:8404) shows roach2 as DOWN within about 4 s. The other nodes keep
serving reads and writes, because each range still has 2 of its 3 replicas, which is a majority.

```bash
docker compose start roach2      # rejoins and catches up automatically
```

For the **application-level** proof (orders keep succeeding while the node is down, with no
lost or duplicated orders), run:

```bash
python stress_tests/node_failure_test.py --stop-node roach2 --stop-at 15 --start-at 40
```

Note: stopping **2 of 3** nodes makes ranges lose their majority, so the cluster stops
accepting writes. This is expected Raft behaviour. Tolerating 2 failures would take 5 nodes.

## 4. Load spread

```bash
docker compose exec roach1 cockroach sql --insecure --host=roach1 -f /db/split_ranges.sql   # optional
docker compose exec roach1 cockroach node status --ranges --insecure --host=roach1          # leaseholders per node
```

While running Locust, take screenshots of DB Console → Metrics → SQL (queries per node) and
Hardware (CPU per node).

## 5. Connection strings

- From your machine: `postgresql://root@localhost:26257/inventory?sslmode=disable`
- From another container in this compose project: `postgresql://root@haproxy:26257/inventory?sslmode=disable`
- With fallback hosts (used in `.env.example`): `postgresql://root@localhost:26257,localhost:26258,localhost:26259,localhost:26260/inventory?sslmode=disable&connect_timeout=5`

## 6. Reset

```bash
docker compose down -v     # deletes the data volumes; next `up` starts fresh
```
