-- =====================================================================
-- Commercial Store Inventory System - Database Schema
-- Target : CockroachDB v23.1
-- Course : Distributed Database Systems (Alexandria University, Fall 2026)
--
-- Run with:  cockroach sql --insecure --host=<host>:26257 -f db/schema.sql
-- Safe to run more than once (IF NOT EXISTS everywhere).
--
-- Design rules used everywhere (explained in docs/database_design.md):
--   * Every primary key is a random UUID (gen_random_uuid()), so new rows
--     are spread over many ranges/nodes instead of all hitting one range.
--   * No index starts with a timestamp column (that would make a write
--     hotspot, because "now" is always at the end of the index).
--   * Stock can never go negative: CHECK (quantity >= 0) is the last line
--     of defence even if application code has a bug.
--   * Every stock change is also written to stock_movements, so the current
--     quantity can always be re-checked against the full history.
-- =====================================================================

CREATE DATABASE IF NOT EXISTS inventory;
SET database = inventory;

-- ---------------------------------------------------------------------
-- 1. warehouses : the stores / storage locations that hold stock
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS warehouses (
    warehouse_id UUID        NOT NULL DEFAULT gen_random_uuid(),
    code         STRING      NOT NULL,              -- short readable code, e.g. ALX-01
    name         STRING      NOT NULL,
    city         STRING      NOT NULL,
    status       STRING      NOT NULL DEFAULT 'active',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT warehouses_pkey            PRIMARY KEY (warehouse_id),
    CONSTRAINT warehouses_code_key        UNIQUE (code),
    CONSTRAINT warehouses_code_not_blank  CHECK (length(trim(code)) > 0),
    CONSTRAINT warehouses_name_not_blank  CHECK (length(trim(name)) > 0),
    CONSTRAINT warehouses_status_valid    CHECK (status IN ('active', 'closed'))
);

-- ---------------------------------------------------------------------
-- 2. products : the catalogue of things the store sells
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS products (
    product_id  UUID          NOT NULL DEFAULT gen_random_uuid(),
    sku         STRING        NOT NULL,             -- stock keeping unit, unique per product
    name        STRING        NOT NULL,
    category    STRING        NOT NULL DEFAULT 'general',
    unit_price  DECIMAL(12,2) NOT NULL,             -- DECIMAL, never FLOAT, for money
    status      STRING        NOT NULL DEFAULT 'active',
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),

    CONSTRAINT products_pkey              PRIMARY KEY (product_id),
    CONSTRAINT products_sku_key           UNIQUE (sku),
    CONSTRAINT products_sku_not_blank     CHECK (length(trim(sku)) > 0),
    CONSTRAINT products_name_not_blank    CHECK (length(trim(name)) > 0),
    CONSTRAINT products_price_non_negative CHECK (unit_price >= 0),
    CONSTRAINT products_status_valid      CHECK (status IN ('active', 'discontinued')),

    INDEX products_category_idx (category)
);

-- ---------------------------------------------------------------------
-- 3. customers : people who place orders
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS customers (
    customer_id UUID        NOT NULL DEFAULT gen_random_uuid(),
    full_name   STRING      NOT NULL,
    email       STRING      NOT NULL,
    phone       STRING      NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT customers_pkey           PRIMARY KEY (customer_id),
    CONSTRAINT customers_email_key      UNIQUE (email),
    CONSTRAINT customers_name_not_blank CHECK (length(trim(full_name)) > 0),
    CONSTRAINT customers_email_has_at   CHECK (email LIKE '%_@_%')
);

-- ---------------------------------------------------------------------
-- 4. inventory : how many units of each product each warehouse holds.
--    One row per (warehouse, product). This is the "hot" table: every
--    order, restock and stock transfer updates rows here.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS inventory (
    warehouse_id  UUID        NOT NULL,
    product_id    UUID        NOT NULL,
    quantity      INT8        NOT NULL DEFAULT 0,
    reorder_level INT8        NOT NULL DEFAULT 10,  -- "low stock" when quantity <= this
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT inventory_pkey PRIMARY KEY (warehouse_id, product_id),
    CONSTRAINT inventory_warehouse_fkey FOREIGN KEY (warehouse_id)
        REFERENCES warehouses (warehouse_id) ON DELETE RESTRICT,
    CONSTRAINT inventory_product_fkey FOREIGN KEY (product_id)
        REFERENCES products (product_id) ON DELETE RESTRICT,
    CONSTRAINT inventory_quantity_non_negative      CHECK (quantity >= 0),
    CONSTRAINT inventory_reorder_level_non_negative CHECK (reorder_level >= 0),

    INDEX inventory_product_idx (product_id)        -- "where is this product stocked?" + FK support
);

-- ---------------------------------------------------------------------
-- 5. orders : one customer purchase, shipped from one warehouse
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orders (
    order_id     UUID          NOT NULL DEFAULT gen_random_uuid(),
    customer_id  UUID          NOT NULL,
    warehouse_id UUID          NOT NULL,
    status       STRING        NOT NULL DEFAULT 'placed',
    total_amount DECIMAL(14,2) NOT NULL,
    created_at   TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ   NOT NULL DEFAULT now(),

    CONSTRAINT orders_pkey PRIMARY KEY (order_id),
    CONSTRAINT orders_customer_fkey FOREIGN KEY (customer_id)
        REFERENCES customers (customer_id) ON DELETE RESTRICT,
    CONSTRAINT orders_warehouse_fkey FOREIGN KEY (warehouse_id)
        REFERENCES warehouses (warehouse_id) ON DELETE RESTRICT,
    CONSTRAINT orders_total_non_negative CHECK (total_amount >= 0),
    CONSTRAINT orders_status_valid       CHECK (status IN ('placed', 'cancelled')),

    INDEX orders_customer_idx  (customer_id, created_at DESC),  -- a customer's order history
    INDEX orders_warehouse_idx (warehouse_id)                   -- FK support
);

-- ---------------------------------------------------------------------
-- 6. order_items : the lines of an order (product + quantity + price)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS order_items (
    order_id   UUID          NOT NULL,
    product_id UUID          NOT NULL,
    quantity   INT8          NOT NULL,
    unit_price DECIMAL(12,2) NOT NULL,              -- price at the moment of the order

    CONSTRAINT order_items_pkey PRIMARY KEY (order_id, product_id),
    CONSTRAINT order_items_order_fkey FOREIGN KEY (order_id)
        REFERENCES orders (order_id) ON DELETE RESTRICT,
    CONSTRAINT order_items_product_fkey FOREIGN KEY (product_id)
        REFERENCES products (product_id) ON DELETE RESTRICT,
    CONSTRAINT order_items_quantity_positive    CHECK (quantity > 0),
    CONSTRAINT order_items_price_non_negative   CHECK (unit_price >= 0),

    INDEX order_items_product_idx (product_id)      -- FK support
);

-- ---------------------------------------------------------------------
-- 7. stock_movements : append-only history of EVERY stock change.
--    For every inventory row:  quantity = SUM(quantity_change)
--    (db/verify.sql and GET /reports/consistency check this).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_movements (
    movement_id     UUID        NOT NULL DEFAULT gen_random_uuid(),
    warehouse_id    UUID        NOT NULL,
    product_id      UUID        NOT NULL,
    quantity_change INT8        NOT NULL,           -- + adds stock, - removes stock
    reason          STRING      NOT NULL,
    order_id        UUID        NULL,               -- set for 'sale' and 'order_cancel'
    note            STRING      NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT stock_movements_pkey PRIMARY KEY (movement_id),
    CONSTRAINT stock_movements_inventory_fkey FOREIGN KEY (warehouse_id, product_id)
        REFERENCES inventory (warehouse_id, product_id) ON DELETE RESTRICT,
    CONSTRAINT stock_movements_order_fkey FOREIGN KEY (order_id)
        REFERENCES orders (order_id) ON DELETE RESTRICT,
    CONSTRAINT stock_movements_change_not_zero CHECK (quantity_change <> 0),
    CONSTRAINT stock_movements_reason_valid CHECK (reason IN (
        'initial', 'restock', 'sale', 'order_cancel',
        'transfer_out', 'transfer_in', 'adjustment')),
    CONSTRAINT stock_movements_order_reason CHECK (
        (reason IN ('sale', 'order_cancel')) = (order_id IS NOT NULL)),

    INDEX stock_movements_item_idx  (warehouse_id, product_id, created_at DESC),  -- history of one stock row + FK
    INDEX stock_movements_order_idx (order_id)                                     -- FK support
);

-- ---------------------------------------------------------------------
-- 8. idempotency_keys : makes retried write requests safe.
--    The client sends a unique key with every order / restock / transfer.
--    If the same key arrives again (client retry after a timeout, a node
--    crash, a lost response ...) the saved response is returned instead
--    of doing the work twice.
--    Rows expire after 24 h and are deleted automatically by CockroachDB
--    row-level TTL (ttl_expiration_expression).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key STRING      NOT NULL,
    operation       STRING      NOT NULL,
    request_hash    STRING      NOT NULL,           -- SHA-256 of the request body
    status          STRING      NOT NULL DEFAULT 'in_progress',
    response_body   JSONB       NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL DEFAULT now() + INTERVAL '24 hours',

    CONSTRAINT idempotency_keys_pkey PRIMARY KEY (idempotency_key),
    CONSTRAINT idempotency_keys_key_not_blank CHECK (length(trim(idempotency_key)) > 0),
    CONSTRAINT idempotency_keys_operation_valid CHECK (operation IN (
        'place_order', 'restock', 'stock_transfer')),
    CONSTRAINT idempotency_keys_status_valid CHECK (status IN ('in_progress', 'completed')),
    CONSTRAINT idempotency_keys_completed_has_response CHECK (
        status <> 'completed' OR response_body IS NOT NULL)
) WITH (ttl_expiration_expression = 'expires_at', ttl_job_cron = '@hourly');
