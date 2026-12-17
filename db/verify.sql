-- =====================================================================
-- Consistency checks for the inventory database.
-- Run any time (also after load tests or node-failure tests):
--   cockroach sql --insecure --host=localhost:26257 -f db/verify.sql
-- EXPECTED RESULT: every query returns 0 rows.
-- =====================================================================

SET database = inventory;

-- 1) Stock rows whose quantity does not match their movement history.
SELECT i.warehouse_id, i.product_id, i.quantity,
       COALESCE(m.total, 0) AS sum_of_movements
FROM inventory AS i
LEFT JOIN (
    SELECT warehouse_id, product_id, sum(quantity_change) AS total
    FROM stock_movements
    GROUP BY warehouse_id, product_id
) AS m ON m.warehouse_id = i.warehouse_id AND m.product_id = i.product_id
WHERE i.quantity <> COALESCE(m.total, 0);

-- 2) Orders whose total does not equal the sum of their lines.
SELECT o.order_id, o.total_amount, COALESCE(s.lines_total, 0) AS lines_total
FROM orders AS o
LEFT JOIN (
    SELECT order_id, sum(quantity * unit_price) AS lines_total
    FROM order_items
    GROUP BY order_id
) AS s ON s.order_id = o.order_id
WHERE o.total_amount <> COALESCE(s.lines_total, 0);

-- 3) Orders that have no lines at all (should never happen).
SELECT o.order_id
FROM orders AS o
WHERE NOT EXISTS (SELECT 1 FROM order_items AS oi WHERE oi.order_id = o.order_id);
