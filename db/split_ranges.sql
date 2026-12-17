-- 1. First, why do we need this file?
--Remember, CockroachDB divides tables into ranges.
-- Imagine your orders table contains only 10 orders.
-- Because the table is small, CockroachDB might store it in just ONE range.
-- That means one node's leaseholder handles that range.
-- Before splitting -->One range-->All 10 orders-->Leaseholder on Node 1
-- The other nodes might not serve this table's range directly.
-- Your team wants to create more ranges so CockroachDB has more opportunities to distribute their leaseholders across the three nodes.
-- After splitting
-- Node 1 Range
-- Node 2 Range
-- Node 3 Range

-- This tells CockroachDB:"Use the inventory database for the following commands." Your database is called inventory.
SET database = inventory;

-- inventory: primary key starts with warehouse_id -> one range per seeded warehouse.
-- ALTER TABLE inventory = work on the inventory table.
-- SPLIT AT VALUES = divide the table at specific points.
-- First UUID = first splitting point.
-- Second UUID = second splitting point.
-- Why 3 ranges?
-- Range 1 Warehouse IDs before the first splitting point.
-- Range 2 Warehouse IDs between the two splitting points.
-- Range 3 Warehouse IDs after the second splitting point.
-- Why do we do this?
-- To give CockroachDB multiple ranges that it can distribute across the 3 database nodes, helping spread the workload.
-- Important: Splitting creates 3 ranges, but it doesn't guarantee each range will be assigned to a different node.
-- Why?So the inventory data has multiple ranges that can be distributed across the nodes.
--The UUIDs are the two long values inside the parentheses:
--First UUID:a0000000-0000-4000-8000-000000000002
--Second UUID:a0000000-0000-4000-8000-000000000003
ALTER TABLE inventory SPLIT AT VALUES
    ('a0000000-0000-4000-8000-000000000002'),
    ('a0000000-0000-4000-8000-000000000003');

-- Tables with random UUID keys: split the UUID space into 4 equal parts.
-- Your orders table uses random UUIDs as primary keys.
-- Your team creates three split points.
-- This divides the UUID key space into four ranges.
-- Orders table: 4 ranges
-- Range 1: Before 4000...
-- Range 2: 4000... to 8000...
-- Range 3: 8000... to C000...
-- Range 4: After C000...
-- Why four ranges? That's okay. The 4 ranges can be distributed across the 3 nodes. One node can manage more than one range.
--Why do we do this?To divide the orders data into smaller pieces so CockroachDB can distribute the workload across the 3 nodes.
ALTER TABLE orders SPLIT AT VALUES
    ('40000000-0000-0000-0000-000000000000'),-- 1st splitting point → creates Range 1 and Range 2.
    ('80000000-0000-0000-0000-000000000000'),-- 2nd splitting point → creates Range 3.
    ('c0000000-0000-0000-0000-000000000000'); -- 3rd splitting point → creates Range 4.

-- This table also uses random UUID keys.
-- It is divided into four ranges for better distribution.
ALTER TABLE stock_movements SPLIT AT VALUES
    ('40000000-0000-0000-0000-000000000000'),
    ('80000000-0000-0000-0000-000000000000'),
    ('c0000000-0000-0000-0000-000000000000');

-- See the ranges of a table and the nodes holding their replicas:
-- This command lets you see how many ranges the inventory table has and where they are located.
--"We want to check whether our table was successfully divided into ranges."
SHOW RANGES FROM TABLE inventory;

--This checks information about the database nodes and their ranges.
--What is a leaseholder?A leaseholder is the node responsible for coordinating reads and writes for a particular range.
--For example:
-- - Range 1 → Node 1 is leaseholder.
-- - Range 2 → Node 2 is leaseholder.
-- - Range 3 → Node 3 is leaseholder.
--This is why your team wants to check leaseholders: to see whether the work is distributed.
-- Leaseholders per node:  cockroach node status --ranges --insecure --host=roach1

--- Node: A database server (you have 3).
-- Range: A piece of data.
-- Leaseholder: The node responsible for managing that piece of data.