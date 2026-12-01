-- Sales, sale lines and expenses. (gsingh's area)
--
-- Conventions follow inventory/models.sql:
--   Money: integer cents (floats can't store 0.10 exactly).
--   Timestamps: UTC TEXT, 'YYYY-MM-DD HH:MM:SS'.
--
-- businesses and products belong to other modules, so finances.init_app runs
-- after inventory.init_app and only references those tables.

-- One completed sale: the receipt.
CREATE TABLE IF NOT EXISTS sales (
    id             INTEGER PRIMARY KEY,
    business_id    INTEGER NOT NULL REFERENCES businesses(id),
    sold_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    total_cents    INTEGER NOT NULL DEFAULT 0 CHECK (total_cents >= 0),
    payment_method TEXT NOT NULL DEFAULT 'cash'
                   CHECK (payment_method IN ('cash', 'card', 'transfer', 'other')),
    note           TEXT,
    import_ref     TEXT   -- sale_ref from an imported file; blocks importing it twice
);
CREATE INDEX IF NOT EXISTS idx_sales_business ON sales (business_id, sold_at);

-- One line on a receipt.
-- name and unit_price_cents are copied, not looked up: a receipt has to stay
-- true to the moment of sale even after the product is renamed or repriced.
-- unit_cost_cents captures inventory cost at the sale date for net income.
-- product_id is NULL for a one-off line that isn't a stocked product.
CREATE TABLE IF NOT EXISTS sale_items (
    id               INTEGER PRIMARY KEY,
    sale_id          INTEGER NOT NULL REFERENCES sales(id),
    product_id       INTEGER REFERENCES products(id),
    name             TEXT NOT NULL,
    quantity         INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    unit_cost_cents  INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_cents >= 0),
    line_total_cents INTEGER NOT NULL CHECK (line_total_cents >= 0)
);
CREATE INDEX IF NOT EXISTS idx_sale_items_sale ON sale_items (sale_id);

-- Money going out. Not tied to inventory.
CREATE TABLE IF NOT EXISTS expenses (
    id           INTEGER PRIMARY KEY,
    business_id  INTEGER NOT NULL REFERENCES businesses(id),
    category     TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    spent_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note         TEXT
);
CREATE INDEX IF NOT EXISTS idx_expenses_business ON expenses (business_id, spent_at);
