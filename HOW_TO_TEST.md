# How to test this project (about 20 minutes)

## Before you start
- Install **Docker Desktop**, open it and wait for **Engine running**.
- Install **Python 3.11 or newer** and **VS Code**.
- Unzip the folder. In VS Code: File > Open Folder > the folder that has `docker-compose.yml`.
- Docker says virtualization is disabled? Turn it on first (on a normal PC, in the BIOS).

On **Mac**, use `python3` instead of `python` in step 2, `.venv/bin/python` instead of
`.venv\Scripts\python`, and `cp` instead of `copy`.

## 1. Start the database
    docker compose up -d
    docker compose logs migrate
Wait until the last line says `schema + seed loaded` (run the second command again if needed).

## 2. Start the app (Terminal 1, leave it running)
    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    copy .env.example .env
    .venv\Scripts\python -m uvicorn app.main:app --port 8000
Open http://localhost:8000/health/db. Expect `connected` and `"live_nodes": 3`.

## 3. Tests (Terminal 2: press + in VS Code, same folder)
Run one at a time. Each must end with **TEST PASSED**.

    .venv\Scripts\python stress_tests/concurrent_insertions.py
    .venv\Scripts\python stress_tests/concurrent_orders.py
    .venv\Scripts\python stress_tests/idempotency_test.py
    .venv\Scripts\python stress_tests/node_failure_test.py --duration 90 --stop-at 15 --start-at 60 --stop-node roach2

During the last one, refresh http://localhost:8404: `roach2` turns red, then green.
A pause of a few seconds in orders right after it stops can happen.

## 4. Load test (2 minutes)
    docker compose exec roach1 cockroach sql --insecure --host=roach1 -f /db/split_ranges.sql
    .venv\Scripts\python -m locust -f locustfile.py --host http://127.0.0.1:8000 --headless -u 50 -r 5 -t 2m --html locust_report.html
While it runs: http://localhost:8080 > Metrics > Dashboard: Hardware > CPU Percent (3 lines).
At the end, expect 0 fails and gateway nodes 1, 2 and 3.

## 5. Final check and shut down
Open http://localhost:8000/reports/consistency. Expect `"consistent": true`.
Press Ctrl+C in Terminal 1, then run:

    docker compose down

## If something fails
Send the command you ran and the full error text (or a screenshot).
