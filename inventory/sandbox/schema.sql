-- DEMO ONLY. Simulated marketplaces that stand in for Shopify, Etsy and a custom
-- site, so the sync can be shown without real accounts. These tables play the
-- part of the other company's database: our code only reaches them over HTTP.

CREATE TABLE IF NOT EXISTS sandbox_stores (
  id             INTEGER PRIMARY KEY,
  kind           TEXT    NOT NULL,          -- shopify, etsy, custom
  name           TEXT    NOT NULL,
  token          TEXT    NOT NULL,          -- current access token
  refresh_token  TEXT    NOT NULL,
  api_key        TEXT    NOT NULL,
  webhook_secret TEXT    NOT NULL,          -- also the custom site's signing secret
  receiver_url   TEXT,                      -- where order webhooks go
  outage         INTEGER NOT NULL DEFAULT 0 -- 1 = answer every API call with 503
);

CREATE TABLE IF NOT EXISTS sandbox_listings (
  id          INTEGER PRIMARY KEY,
  store_id    INTEGER NOT NULL REFERENCES sandbox_stores(id),
  sku         TEXT    NOT NULL,
  title       TEXT    NOT NULL,
  price_cents INTEGER NOT NULL DEFAULT 0,
  quantity    INTEGER NOT NULL DEFAULT 0,
  UNIQUE (store_id, sku)
);

CREATE TABLE IF NOT EXISTS sandbox_orders (
  id         INTEGER PRIMARY KEY,
  store_id   INTEGER NOT NULL REFERENCES sandbox_stores(id),
  sku        TEXT    NOT NULL,
  quantity   INTEGER NOT NULL,
  created_ts INTEGER NOT NULL
);

-- Every API call the store received, so the demo can show what our adapter sent.
CREATE TABLE IF NOT EXISTS sandbox_log (
  id         INTEGER PRIMARY KEY,
  store_id   INTEGER NOT NULL,
  method     TEXT    NOT NULL,
  path       TEXT    NOT NULL,
  status     INTEGER NOT NULL,
  detail     TEXT    NOT NULL DEFAULT '',
  created_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
