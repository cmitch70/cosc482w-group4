"""Sandbox store data. Plays the other company's side; the inventory module
only talks to it through the adapters' HTTP calls."""

import random
import secrets
import time

STORE_NAMES = {"shopify": "Demo Shopify store", "etsy": "Demo Etsy shop", "custom": "Demo custom site"}


def create_store(db, kind, products):
    """Make a store that already lists the given products, with stale quantities
    (as if they had been typed in by hand last week). Caller holds the transaction."""
    cur = db.execute(
        "INSERT INTO sandbox_stores (kind, name, token, refresh_token, api_key, webhook_secret) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (kind, STORE_NAMES[kind], secrets.token_urlsafe(24), secrets.token_urlsafe(24),
         f"demo-key-{secrets.token_hex(6)}", secrets.token_hex(32)),
    )
    store_id = cur.lastrowid
    for p in products:
        stale = max(0, p["current_inventory"] + random.choice((-3, -2, 2, 4, 6)))
        db.execute(
            "INSERT INTO sandbox_listings (store_id, sku, title, price_cents, quantity) VALUES (?, ?, ?, ?, ?)",
            (store_id, p["sku"], p["name"], p["price_cents"], stale),
        )
    return get_store(db, store_id)


def set_receiver(db, store_id, url):
    db.execute("UPDATE sandbox_stores SET receiver_url = ? WHERE id = ?", (url, store_id))


def get_store(db, store_id):
    return db.execute("SELECT * FROM sandbox_stores WHERE id = ?", (store_id,)).fetchone()


def delete_store(db, store_id):
    for table in ("sandbox_listings", "sandbox_orders", "sandbox_log"):
        db.execute(f"DELETE FROM {table} WHERE store_id = ?", (store_id,))
    db.execute("DELETE FROM sandbox_stores WHERE id = ?", (store_id,))


def log(db, store_id, method, path, status, detail=""):
    with db:
        db.execute("INSERT INTO sandbox_log (store_id, method, path, status, detail) VALUES (?, ?, ?, ?, ?)",
                   (store_id, method, path, status, detail[:300]))


def buy(db, store_id, listing_id, quantity):
    """A customer buys on the channel. Returns the order row id, or raises ValueError."""
    with db:
        listing = db.execute("SELECT * FROM sandbox_listings WHERE id = ? AND store_id = ?",
                             (listing_id, store_id)).fetchone()
        if listing is None:
            raise ValueError("No such listing.")
        if quantity < 1 or listing["quantity"] < quantity:
            raise ValueError(f"Only {listing['quantity']} left.")
        db.execute("UPDATE sandbox_listings SET quantity = quantity - ? WHERE id = ?", (quantity, listing_id))
        cur = db.execute("INSERT INTO sandbox_orders (store_id, sku, quantity, created_ts) VALUES (?, ?, ?, ?)",
                         (store_id, listing["sku"], quantity, int(time.time())))
    return cur.lastrowid, listing
