"""
database.py - how the API connects to CockroachDB.

Simple idea:
  * The app talks to ONE address: HAProxy on port 26257.
  * HAProxy hands every NEW connection to one of the 3 CockroachDB nodes
    (round-robin), and stops sending connections to a node that is down.
  * We keep a small POOL of open connections, so we do not open a new
    connection for every request (that is slow).

Failover in 3 layers:
  1. HAProxy health checks remove a dead node from rotation (~4 s).
  2. The pool checks each connection before giving it to us
     (check=ConnectionPool.check_connection). Dead connections are thrown
     away and replaced by fresh ones (which HAProxy sends to a live node).
  3. If a connection dies in the MIDDLE of a transaction, app/retry.py
     catches the error and runs the whole transaction again on a new
     connection.

Extra safety: DATABASE_URL may list several hosts, e.g.
    postgresql://root@localhost:26257,localhost:26258,localhost:26259/inventory
libpq tries them in order, so even if HAProxy itself is down the app can
still reach a node directly.
"""

import os

from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

# Read settings from the .env file (if it exists).
load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://root@localhost:26257/inventory"
    "?sslmode=disable&connect_timeout=5&application_name=inventory-api",
)

# The pool is created here but only OPENED when the API starts (see main.py).
pool = ConnectionPool(
    conninfo=DATABASE_URL,
    min_size=int(os.getenv("DB_POOL_MIN_SIZE", "4")),    # connections kept open
    max_size=int(os.getenv("DB_POOL_MAX_SIZE", "20")),   # upper limit under load
    # Close connections after 2 minutes. New connections go through HAProxy
    # again, so after a node comes back it starts receiving work again.
    max_lifetime=float(os.getenv("DB_POOL_MAX_LIFETIME", "120")),
    max_idle=60,               # close connections unused for 60 s
    timeout=10,                # wait at most 10 s for a free connection
    check=ConnectionPool.check_connection,  # test a connection before using it
    open=False,
)


def open_pool():
    """Open the pool (called once when the API starts).

    wait=False: the API still starts even if the database is not reachable
    yet; the pool keeps trying in the background.
    """
    pool.open(wait=False)


def close_pool():
    """Close every connection (called once when the API stops)."""
    pool.close()
