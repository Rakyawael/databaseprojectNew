"""
report_service.py - health and consistency checks.

/reports/consistency is used after stress tests and node-failure tests to
PROVE that no stock was lost or duplicated:
  * every inventory quantity equals the sum of its stock movements
  * every order total equals the sum of its lines
"""

import psycopg
from psycopg.rows import dict_row

from app.retry import run_transaction
from app.utils import row_to_dict


def database_info() -> dict:
    """Which database node answered, and how many nodes are live.

    On CockroachDB, crdb_internal.node_id() is the id of the node that our
    connection is attached to (the "gateway" node chosen by HAProxy).
    Calling this many times shows that requests are spread over all nodes.
    """

    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT version() AS version")
            version = cur.fetchone()["version"]
            info = {"database": "CockroachDB" if "CockroachDB" in version else version.split(",")[0]}

            if "CockroachDB" in version:
                cur.execute("SELECT crdb_internal.node_id() AS node_id")
                info["gateway_node_id"] = cur.fetchone()["node_id"]

                # Live node count. Wrapped in a SAVEPOINT (nested transaction)
                # so that if this internal table ever changes, only this
                # extra detail is lost - the health check still works.
                try:
                    with conn.transaction():
                        cur.execute("SELECT count(*) FILTER (WHERE is_live) AS live_nodes, "
                                    "count(*) AS total_nodes FROM crdb_internal.gossip_nodes")
                        info.update(cur.fetchone())
                except psycopg.Error:
                    info["live_nodes"] = None
            else:
                info["gateway_node_id"] = None

            cur.execute("SELECT count(*) AS products FROM products")
            info.update(cur.fetchone())
        return info

    return run_transaction(work)


def consistency_report() -> dict:
    def work(conn):
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT i.warehouse_id, i.product_id, i.quantity,
                       COALESCE(m.total, 0) AS sum_of_movements
                FROM inventory AS i
                LEFT JOIN (
                    SELECT warehouse_id, product_id, sum(quantity_change) AS total
                    FROM stock_movements
                    GROUP BY warehouse_id, product_id
                ) AS m ON m.warehouse_id = i.warehouse_id AND m.product_id = i.product_id
                WHERE i.quantity <> COALESCE(m.total, 0)
                """
            )
            stock_mismatches = [row_to_dict(row) for row in cur.fetchall()]

            cur.execute(
                """
                SELECT o.order_id, o.total_amount, COALESCE(s.lines_total, 0) AS lines_total
                FROM orders AS o
                LEFT JOIN (
                    SELECT order_id, sum(quantity * unit_price) AS lines_total
                    FROM order_items
                    GROUP BY order_id
                ) AS s ON s.order_id = o.order_id
                WHERE o.total_amount <> COALESCE(s.lines_total, 0)
                """
            )
            order_mismatches = [row_to_dict(row) for row in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    (SELECT count(*) FROM orders)          AS orders,
                    (SELECT count(*) FROM stock_movements) AS stock_movements,
                    (SELECT COALESCE(sum(quantity), 0)::INT8 FROM inventory) AS total_units_in_stock
                """
            )
            totals = row_to_dict(cur.fetchone())

        return {
            "consistent": not stock_mismatches and not order_mismatches,
            "stock_mismatches": stock_mismatches,
            "order_total_mismatches": order_mismatches,
            "totals": totals,
        }

    return run_transaction(work)
