-- PROTOTYPE
-- NON-OPERATING PLACEHOLDERS ARE PRESENT. MARKED WITH !


-- Money: integer cents (floats can't store 0.10 exactly).
-- Timestamps: UTC TEXT, 'YYYY-MM-DD HH:MM:SS'.


-- One business location. All location-owned feature tables reference its id.
CREATE TABLE IF NOT EXISTS businesses (
  id                 INTEGER PRIMARY KEY,
  name               TEXT    NOT NULL,
  type               TEXT    NOT NULL DEFAULT 'retail',
  inventory_override INTEGER,           -- NULL = follow type, 1 = force on, 0 = force off
  address            TEXT    NOT NULL DEFAULT '',
  phone              TEXT    NOT NULL DEFAULT '',
  email              TEXT    NOT NULL DEFAULT ''
);

-- One sellable item (or variant).
CREATE TABLE IF NOT EXISTS products (
  id            INTEGER PRIMARY KEY,
  business_id   INTEGER NOT NULL REFERENCES businesses(id),
  sku           TEXT    NOT NULL CHECK (sku = UPPER(sku)),
  name          TEXT    NOT NULL,
  price_cents   INTEGER NOT NULL DEFAULT 0 CHECK (price_cents >= 0),
  cost_cents    INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
  current_inventory INTEGER NOT NULL DEFAULT 0 CHECK (current_inventory >= 0),
  reorder_point INTEGER NOT NULL DEFAULT 0 CHECK (reorder_point >= 0),
  image_filename TEXT,
  is_active     INTEGER NOT NULL DEFAULT 1,
  updated_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (business_id, sku)
);

-- Custom fields are location-specific and do not alter the core product schema.
CREATE TABLE IF NOT EXISTS inventory_custom_columns (
  id          INTEGER PRIMARY KEY,
  business_id INTEGER NOT NULL REFERENCES businesses(id),
  name        TEXT NOT NULL,
  UNIQUE (business_id, name)
);
CREATE TABLE IF NOT EXISTS product_custom_values (
  product_id INTEGER NOT NULL REFERENCES products(id),
  column_id  INTEGER NOT NULL REFERENCES inventory_custom_columns(id),
  value      TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (product_id, column_id)
);

-- Append-only ledger: one row per stock change. No UPDATE or DELETE.
CREATE TABLE IF NOT EXISTS stock_movements (
  id          INTEGER PRIMARY KEY,
  product_id  INTEGER NOT NULL REFERENCES products(id),
  delta       INTEGER NOT NULL CHECK (delta <> 0),
  reason      TEXT    NOT NULL CHECK (reason IN ('receive','sale','adjust','count','return','import')),
  source      TEXT    NOT NULL,         -- 'ui', 'csv', 'pos', 'channel:<name>'
  user_id     INTEGER,                  -- NULL for automated sources
  created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_movements_product ON stock_movements (product_id, id);

-- A connected storefront (Shopify, Etsy, custom site, fake).
CREATE TABLE IF NOT EXISTS channels (
  id                 INTEGER PRIMARY KEY,
  business_id        INTEGER NOT NULL REFERENCES businesses(id),
  kind               TEXT    NOT NULL,
  display_name       TEXT    NOT NULL,
  is_enabled         INTEGER NOT NULL DEFAULT 1,
  credentials_ref    INTEGER,
  last_reconciled_at TEXT,
  config             TEXT    NOT NULL DEFAULT '{}',  -- JSON: shop domain, ids, api_base. No secrets.
  needs_reconnect    INTEGER NOT NULL DEFAULT 0,     -- 1 after the channel rejects our token
  last_error         TEXT
);

-- Maps a local product to the channel's own listing id.
CREATE TABLE IF NOT EXISTS channel_listings (
  id                  INTEGER PRIMARY KEY,
  channel_id          INTEGER NOT NULL REFERENCES channels(id),
  product_id          INTEGER NOT NULL REFERENCES products(id),
  external_id         TEXT,
  external_variant_id TEXT,
  last_pushed_qty     INTEGER,
  last_seen_qty       INTEGER,
  UNIQUE (channel_id, product_id)
);

-- Work waiting to be pushed to a channel (the "transactional outbox").
CREATE TABLE IF NOT EXISTS sync_outbox (
  id              INTEGER PRIMARY KEY,
  product_id      INTEGER NOT NULL REFERENCES products(id),
  channel_id      INTEGER NOT NULL REFERENCES channels(id),
  target_qty      INTEGER NOT NULL,
  status          TEXT    NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','in_flight','done','failed','dead')),
  attempts        INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_error      TEXT,
  created_at      TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_outbox_ready ON sync_outbox (status, next_attempt_at);

-- What was sent to a channel and what came back (secrets stripped).
CREATE TABLE IF NOT EXISTS sync_audit (
  id               INTEGER PRIMARY KEY,
  outbox_id        INTEGER REFERENCES sync_outbox(id),
  channel_id       INTEGER NOT NULL REFERENCES channels(id),
  request_summary  TEXT,
  http_status      INTEGER,
  response_summary TEXT,
  created_at       TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Encrypted channel tokens (the token vault). Plain-text tokens never land here.
CREATE TABLE IF NOT EXISTS credentials (
  id         INTEGER PRIMARY KEY,
  channel_id INTEGER NOT NULL REFERENCES channels(id),
  ciphertext BLOB    NOT NULL,
  expires_at TEXT
);

-- Orders already taken from a channel. UNIQUE makes a repeated webhook a no-op.
CREATE TABLE IF NOT EXISTS channel_orders (
  id          INTEGER PRIMARY KEY,
  channel_id  INTEGER NOT NULL REFERENCES channels(id),
  external_id TEXT    NOT NULL,
  summary     TEXT    NOT NULL DEFAULT '',
  received_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (channel_id, external_id)
);
