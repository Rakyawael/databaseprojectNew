"""
Unit tests for app/retry.py and app/idempotency.py.

They do NOT need a database: we replace the connection pool with a fake
one, and make a fake "transaction" fail on purpose.

Run:  python -m pytest -v tests
"""

import psycopg
import pytest
from psycopg import errors as pg_errors
from psycopg_pool import PoolTimeout

from app import retry
from app.idempotency import request_hash


# We use fake objects because we want to test our code without needing a real database

class FakeTransaction:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False   # do not hide errors


class FakeConnection:
    def transaction(self):
        return FakeTransaction()


class FakePool:
    """Stands in for psycopg_pool.ConnectionPool."""

    def __init__(self):
        self.connections_given = 0

    def connection(self):
        pool = self

        class _Ctx:
            def __enter__(self_inner):
                pool.connections_given += 1
                return FakeConnection()

            def __exit__(self_inner, *exc):
                return False

        return _Ctx()


#Fixture: something pytest gets ready before a test, it sets up the fake pool
#Monkeypatching: swapping a real thing for a fake one during a test. Afterwards, the real one comes back
@pytest.fixture(autouse=True)
def fake_pool(monkeypatch):
    pool = FakePool() #Creates a new fake connection pool
    monkeypatch.setattr(retry, "pool", pool)#retry.py tries to use its pool,
    #it will use our FakePool instead of the real database connection pool
    monkeypatch.setattr(retry.time, "sleep", lambda seconds: None)  # no real waiting
    return pool  #Your code normally pauses before trying again in tests we turn the pause off so they finish fast

#very useful because we don't want to manually write a different fake operation for every test
#Instead, we create one function that can fail a specified number of times and then succeed
def failing_then_ok(error, failures):

    calls = {"count": 0} #use it to count how many times the operation executes

    def operation(conn):
        calls["count"] += 1
        if calls["count"] <= failures:
            raise error
        return "done"

    return operation, calls


# ----------------------------- tests -------------------------------------

def test_serialization_failure_is_retried(fake_pool): #whether a serialization failure is retried
    operation, calls = failing_then_ok(pg_errors.SerializationFailure("restart transaction"), 3)#creates our fake operation
    assert retry.run_transaction(operation) == "done"
    assert calls["count"] == 4                 # 3 failures + 1 success
    assert fake_pool.connections_given == 4    # a fresh connection every time


def test_lost_connection_is_retried(fake_pool): #Lost connection is retried
    # A node going down gives an OperationalError without SQLSTATE.
    operation, calls = failing_then_ok(psycopg.OperationalError("server closed the connection"), 2)
    assert retry.run_transaction(operation) == "done"
    assert calls["count"] == 3


def test_ambiguous_commit_and_shutdown_are_retried(): #Ambiguous commit and shutdown are retried
     #checks three different retryable database errors
    assert retry.is_retryable(pg_errors.lookup("40003")("result is ambiguous"))#I don't know if it was saved
    assert retry.is_retryable(pg_errors.AdminShutdown("node is draining"))#if a node is closing, make sure we retry
    assert retry.is_retryable(pg_errors.DeadlockDetected("deadlock"))
    #it creates a fake deadlock error and checks the answer is True, meaning retry


def test_gives_up_after_max_attempts():#check whether our retry mechanism stops after reaching the maximum number of attempts
    operation, calls = failing_then_ok(pg_errors.SerializationFailure("always"), 100)
    with pytest.raises(pg_errors.SerializationFailure):
        retry.run_transaction(operation, max_attempts=3)#8yrt el max mn 12 l 3 asr3
    assert calls["count"] == 3

#not every error should be retried 
@pytest.mark.parametrize("error", [   #allows us to run the same test multiple times using different input values
    #UniqueViolation: it already exists (same SKU twice)
#CheckViolation: the value breaks a rule (stock below zero)
#ForeignKeyViolation: it points to something that doesn't exist an order for a missing product
    
    
    pg_errors.UniqueViolation("duplicate sku"),
    pg_errors.CheckViolation("quantity >= 0"),
    pg_errors.ForeignKeyViolation("missing product"),
])
def test_data_errors_are_not_retried(error): #error parameter receives one of the three errors each time pytest runs this test
    operation, calls = failing_then_ok(error, 1)
    with pytest.raises(type(error)):
        retry.run_transaction(operation)#not retryable errors the function should raise the error immediately
    assert calls["count"] == 1


def test_pool_timeout_is_not_retried(): #Pool timeout is not retried
    assert not retry.is_retryable(PoolTimeout("no free connection"))

#checks that our retry mechanism doesn't interfere with business logic
def test_business_errors_pass_through():
    from app.errors import OutOfStockError
    operation, calls = failing_then_ok(OutOfStockError("no stock"), 1)
    with pytest.raises(OutOfStockError):
        retry.run_transaction(operation)
    assert calls["count"] == 1
    # If a customer tries to buy a product and there is no stock, our application 
    # should return the out-of-stock error instead of repeatedly trying the same purchase


def test_backoff_grows_but_is_capped(): #tetst check waiting-time calculation behaves correctly
    
    for attempt in range(1, 20): #We test the delay for many different attempt numbers
        assert 0 < retry.backoff_delay(attempt) <= retry.MAX_DELAY * 1.5
#means the waiting time must be greater than zero
#means the waiting time must not exceed 1.5 times the maximum base delay
#random.uniform(0.5, 1.5)


# A request hash is a value calculated from the request's information
# We can use it to identify whether two requests contain the same operation and data
def test_request_hash_is_stable_and_detects_changes():
    a = request_hash("place_order", {"x": 1, "y": [1, 2]})    #We store the resulting hash in variable a
    b = request_hash("place_order", {"y": [1, 2], "x": 1})   # same data, other key order
    c = request_hash("place_order", {"x": 2, "y": [1, 2]})   # different data
    d = request_hash("restock", {"x": 1, "y": [1, 2]})       # different operation
    assert a == b
    assert a != c
    assert a != d
