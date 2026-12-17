"""
idempotency.py - "idempotent sends": the same request sent twice must only
take effect ONCE.

The problem:
  A client sends "place order", the order is committed, but the response
  is lost (network glitch, the node died just after COMMIT, a timeout ...).
  The client does not know if it worked, so it sends the request again.
  Without protection the customer would be charged / stock removed twice.

The solution:
  The client creates a unique idempotency_key (e.g. a UUID) for every new
  logical request and sends the SAME key on every retry of that request.

  Inside the SAME database transaction that does the real work we:
    1. INSERT the key into idempotency_keys (status 'in_progress').
       - If the insert works, this is the first time: do the work.
       - If the key already exists: the request was already done.
         Return the saved response instead of doing the work again.
    2. Do the work (change stock, create order ...).
    3. UPDATE the key row: status 'completed' + the response JSON.
  Because steps 1-3 commit together (or roll back together), there can
  never be "stock changed but key missing" or "key saved but no stock
  change".

  If two copies of the request arrive at the SAME time, the second INSERT
  waits for the first transaction (CockroachDB write intent) or gets a
  40001 error and is retried by app/retry.py. Either way it then sees the
  committed key and returns the saved response.

  Note: if the request FAILS (e.g. out of stock), the transaction rolls
  back, so the key is not stored. Sending the same key again simply tries
  again - which is what a client wants.
"""

import hashlib
import json

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.errors import ConflictError, IdempotencyKeyReusedError


def request_hash(operation: str, payload: dict) -> str:
    """SHA-256 fingerprint of a request body (without the key itself).

    Used to detect a client re-using one key for a DIFFERENT request.
    sort_keys=True makes the text identical every time for the same data.
    """
    text = json.dumps({"operation": operation, "payload": payload},
                      sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def claim_key(conn, key: str, operation: str, req_hash: str) -> dict | None:
    """Step 1: try to claim the key inside the current transaction.

    Returns:
      None  -> the key is new; the caller must do the work.
      dict  -> the request was already completed; this is the saved
               response and the caller must return it without doing work.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            INSERT INTO idempotency_keys (idempotency_key, operation, request_hash, status)
            VALUES (%s, %s, %s, 'in_progress')
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING idempotency_key
            """,
            (key, operation, req_hash),
        )
        if cur.fetchone() is not None:
            return None  # we inserted it -> first time we see this request

        # The key already exists: read what is stored for it.
        cur.execute(
            """
            SELECT operation, request_hash, status, response_body
            FROM idempotency_keys
            WHERE idempotency_key = %s
            """,
            (key,),
        )
        existing = cur.fetchone()

    if existing is None:
        # Only possible if the row expired and was deleted between the two
        # statements above. Very rare; the client can simply send again.
        raise ConflictError("Idempotency key state changed, please retry the request")

    if existing["operation"] != operation or existing["request_hash"] != req_hash:
        raise IdempotencyKeyReusedError(
            "This idempotency_key was already used for a different request. "
            "Use a new key for a new request."
        )

    if existing["status"] == "completed":
        saved = dict(existing["response_body"])
        saved["idempotent_replay"] = True   # tell the client this is a replay
        return saved

    # 'in_progress' rows are never committed (they are always updated to
    # 'completed' in the same transaction), so we should not get here.
    raise ConflictError("A request with this idempotency_key is still being processed")


def complete_key(conn, key: str, response: dict) -> None:
    """Step 3: mark the key completed and store the response to replay."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE idempotency_keys
            SET status = 'completed',
                response_body = %s
            WHERE idempotency_key = %s
            """,
            (Jsonb(response), key),
        )
