"""
retry.py - run a database transaction and retry it when that is safe.

Why do we need this?
  CockroachDB always uses SERIALIZABLE isolation. When two transactions
  touch the same rows at the same time (e.g. two customers buy the last
  unit of the same product), CockroachDB may abort one of them with
  SQLSTATE 40001 "restart transaction". The CockroachDB docs say the
  client must then run the WHOLE transaction again.

  Also, when a node is stopped, the connection we were using breaks.
  We then want to try again on a new connection (HAProxy sends it to a
  live node). This is "connection failover".

What we retry:
  * 40001  serialization failure  -> conflict with another transaction
  * 40003  statement completion unknown -> the COMMIT result is unknown
           (the node died while committing). Retrying is only safe because
           every stock-changing request has an idempotency key.
  * 40P01  deadlock detected
  * 57P01 / 57P02 / 57P03  the node is shutting down / not ready
  * class 08 errors and "connection lost" errors with no SQLSTATE

What we do NOT retry:
  * business errors (out of stock, not found ...) - retrying cannot help
  * constraint errors (duplicate SKU, bad foreign key ...)
  * PoolTimeout - no connection was free for 10 s; retrying would only make
    the user wait longer, so we answer 503 and let the client retry.
"""

# if two customers are trying to buy the same product, I'm trying to prevent '
# 'the clash. I'm trying to prevent it by using serialization isolation. 
# And if a conflict happens, we retry

import logging
import random
import time

import psycopg
from psycopg_pool import PoolTimeout

from app.database import pool

logger = logging.getLogger("inventory.retry")

MAX_ATTEMPTS = 12       # 1 normal try + 11 retries
BASE_DELAY = 0.05       # seconds before the 1st retry
MAX_DELAY = 2.0         # never wait more than this between tries

RETRYABLE_SQLSTATES = {"40001", "40003", "40P01", "57P01", "57P02", "57P03"}

#decide whether an error is worth retrying
def is_retryable(error: Exception) -> bool:
    """Return True if running the transaction again may succeed."""
    if isinstance(error, PoolTimeout):
        return False
    if not isinstance(error, psycopg.Error): #database error
        return False

    sqlstate = error.sqlstate #btdy l kol error code 
    if sqlstate in RETRYABLE_SQLSTATES:
        return True
    if sqlstate is not None and sqlstate.startswith("08"):   # connection exception class
        return True
    # A connection that died (node stopped, socket closed ...) raises an
    # OperationalError that has no SQLSTATE because the server never answered
    if sqlstate is None and isinstance(error, psycopg.OperationalError): #connection died
        return True
    return False

#purpose is to calculate how long the application should wait before trying again
def backoff_delay(attempt: int) -> float:
    """Exponential backoff with jitter: ~0.05, 0.1, 0.2, 0.4 ... seconds.

    This technique is called exponential backoff
   Instead of retrying immediately every time, we gradually increase the waiting time
    """
    delay = min(MAX_DELAY, BASE_DELAY * (2 ** (attempt - 1)))

# generates a random decimal between 0.5 and 1.5.
# We multiply the delay by that random number.
# This gives us a slightly different waiting time for each retry
    return delay * random.uniform(0.5, 1.5)


def run_transaction(operation, max_attempts: int = MAX_ATTEMPTS):
    """operation represents the database operation we want to execute
    """

    #loop allows us to try the transaction again when a retryable error happens
    for attempt in range(1, max_attempts + 1):
        try:
            #borrow a database connection so we can communicate with the database
            with pool.connection() as conn:
                # and run everything in one transaction
                # Leaving this block without an error = COMMIT
                # Leaving it with an error            = ROLLBACK
                with conn.transaction():
                    return operation(conn)

        except psycopg.Error as error:  # a database error happened
            if not is_retryable(error) or attempt == max_attempts:
                raise  # give up and pass the error on


# We pass the current attempt number
# It calculates how long we should wait
# We store the result in delay
            delay = backoff_delay(attempt)
            logger.warning(   #A warning is a message that tells us something went wrong but the application may still be able to recover
                "Retryable database error (attempt %d/%d, sqlstate=%s): %s "
                "-> retrying in %.2fs", #insert information about the failed transaction
                attempt, max_attempts, error.sqlstate,
                str(error).splitlines()[0] if str(error) else type(error).__name__, #This extracts the first line of the error message
                delay,
            )
            time.sleep(delay) #pauses the execution of the program
