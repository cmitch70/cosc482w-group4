"""Connecting, linking and removing channels, and the data behind the Sync page.
Every function is scoped by business_id. Nothing here calls a channel's API."""

import json
import re
import secrets as token_gen
import time

from ..channels import ADAPTERS
from ..service import InventoryError, enqueue_push

DEMO_KINDS = ("shopify", "etsy", "custom")


def _insert_channel(db, vault, business_id, kind, name, config, secrets):
    """Create the channel, store its secrets, link every active product and
    queue a first push of our quantities. Caller holds the transaction."""
    cur = db.execute(
        "INSERT INTO channels (business_id, kind, display_name, config) VALUES (?, ?, ?, ?)",
        (business_id, kind, name, json.dumps(config)),
    )
    channel_id = cur.lastrowid
    vault.put(db, channel_id, secrets)
    _link(db, business_id, channel_id)
    return channel_id


def _link(db, business_id, channel_id):
    products = db.execute(
        "SELECT id, current_inventory FROM products p WHERE business_id = ? AND is_active = 1 "
        "AND NOT EXISTS (SELECT 1 FROM channel_listings l WHERE l.channel_id = ? AND l.product_id = p.id)",
        (business_id, channel_id),
    ).fetchall()
    for p in products:
        # external_id stays NULL: the worker looks the SKU up on the channel.
        db.execute("INSERT INTO channel_listings (channel_id, product_id) VALUES (?, ?)", (channel_id, p["id"]))
        enqueue_push(db, p["id"], channel_id, p["current_inventory"])
    return len(products)


def _channel_or_error(db, business_id, channel_id):
    row = db.execute("SELECT * FROM channels WHERE id = ? AND business_id = ?",
                     (channel_id, business_id)).fetchone()
    if row is None:
        raise InventoryError("Channel not found.")
    return row


# --- connecting --------------------------------------------------------------

def connect_demo(db, vault, business_id, kind):
    """Create a simulated store (see inventory/sandbox) and connect it like a real one."""
    from ..sandbox import service as sandbox
    if kind not in DEMO_KINDS:
        raise InventoryError("Choose Shopify, Etsy or Custom site.")
    with db:
        products = db.execute(
            "SELECT sku, name, price_cents, current_inventory FROM products "
            "WHERE business_id = ? AND is_active = 1", (business_id,)).fetchall()
        store = sandbox.create_store(db, kind, products)
        base = f"/sandbox/{kind}/{store['id']}"
        if kind == "shopify":
            config = {"api_base": base, "location_id": f"gid://shopify/Location/{store['id']}"}
            secrets = {"access_token": store["token"], "webhook_secret": store["webhook_secret"]}
        elif kind == "etsy":
            config = {"api_base": base, "token_url": f"{base}/v3/public/oauth/token",
                      "shop_id": str(store["id"])}
            secrets = {"api_key": store["api_key"], "access_token": store["token"],
                       "refresh_token": store["refresh_token"], "expires_at": int(time.time()) + 3600}
        else:
            config = {"url": f"{base}/stock"}
            secrets = {"signing_secret": store["webhook_secret"]}
        config.update(sandbox=True, sandbox_store_id=store["id"])
        channel_id = _insert_channel(db, vault, business_id, kind,
                                     f"Demo {ADAPTERS[kind].label} store", config, secrets)
        sandbox.set_receiver(db, store["id"], f"/inventory/webhooks/{channel_id}")
    return channel_id


def _required(form, field, label):
    value = (form.get(field) or "").strip()
    if not value:
        raise InventoryError(f"{label} is required.")
    return value


def connect_real(db, vault, business_id, kind, form):
    """Connect a real store from the owner's credentials. Returns (channel_id, note)."""
    note = None
    if kind == "shopify":
        shop = _required(form, "shop", "Shop domain").lower().removeprefix("https://").rstrip("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", shop):
            raise InventoryError("Shop domain must look like your-store.myshopify.com.")
        location = _required(form, "location_id", "Location ID")
        if location.isdigit():
            location = f"gid://shopify/Location/{location}"
        config = {"api_base": f"https://{shop}", "location_id": location}
        secrets = {"access_token": _required(form, "access_token", "Admin API access token"),
                   "webhook_secret": _required(form, "webhook_secret", "Webhook signing secret")}
        name = shop
    elif kind == "etsy":
        shop_id = _required(form, "shop_id", "Shop ID")
        if not shop_id.isdigit():
            raise InventoryError("Etsy shop ID is a number.")
        config = {"api_base": "https://openapi.etsy.com",
                  "token_url": "https://api.etsy.com/v3/public/oauth/token", "shop_id": shop_id}
        secrets = {"api_key": _required(form, "api_key", "API key"),
                   "access_token": _required(form, "access_token", "Access token"),
                   "refresh_token": _required(form, "refresh_token", "Refresh token"),
                   "expires_at": 0}   # refresh on first use
        name = f"Etsy shop {shop_id}"
    elif kind == "custom":
        url = _required(form, "url", "Endpoint URL")
        if not url.startswith("https://"):
            raise InventoryError("The endpoint URL must start with https://.")
        signing_secret = token_gen.token_hex(32)
        config, secrets, name = {"url": url}, {"signing_secret": signing_secret}, url
        note = f"Give your site this signing secret (shown once): {signing_secret}"
    else:
        raise InventoryError("Unknown channel type.")
    with db:
        channel_id = _insert_channel(db, vault, business_id, kind, name, config, secrets)
    return channel_id, note


# --- managing ----------------------------------------------------------------

def link_unlinked(db, business_id, channel_id):
    with db:
        _channel_or_error(db, business_id, channel_id)
        return _link(db, business_id, channel_id)


def set_enabled(db, business_id, channel_id, enabled):
    with db:
        _channel_or_error(db, business_id, channel_id)
        db.execute("UPDATE channels SET is_enabled = ? WHERE id = ?", (1 if enabled else 0, channel_id))


def reconnect_demo(db, vault, business_id, channel_id):
    """Demo only: fetch the sandbox store's current token, as re-authorising would."""
    from ..sandbox import service as sandbox
    with db:
        row = _channel_or_error(db, business_id, channel_id)
        config = json.loads(row["config"])
        if not config.get("sandbox"):
            raise InventoryError("Reconnect a real store by removing it and connecting again.")
        store = sandbox.get_store(db, config["sandbox_store_id"])
        secrets = vault.get(db, channel_id) or {}
        secrets["access_token"] = store["token"]
        if row["kind"] == "etsy":
            secrets.update(refresh_token=store["refresh_token"], expires_at=int(time.time()) + 3600)
        vault.put(db, channel_id, secrets)
        db.execute("UPDATE channels SET needs_reconnect = 0, last_error = NULL WHERE id = ?", (channel_id,))


def remove_channel(db, business_id, channel_id):
    from ..sandbox import service as sandbox
    with db:
        row = _channel_or_error(db, business_id, channel_id)
        for table in ("sync_audit", "sync_outbox", "channel_listings", "credentials", "channel_orders"):
            db.execute(f"DELETE FROM {table} WHERE channel_id = ?", (channel_id,))
        db.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
        config = json.loads(row["config"])
        if config.get("sandbox"):
            sandbox.delete_store(db, config["sandbox_store_id"])
    return row["display_name"]


# --- reading -----------------------------------------------------------------

def list_channels(db, business_id):
    rows = db.execute(
        "SELECT c.*, "
        " (SELECT COUNT(*) FROM channel_listings l WHERE l.channel_id = c.id) AS listings, "
        " (SELECT COUNT(*) FROM sync_outbox o WHERE o.channel_id = c.id AND o.status IN ('pending','in_flight')) AS pending, "
        " (SELECT COUNT(*) FROM sync_outbox o WHERE o.channel_id = c.id AND o.status = 'dead') AS dead, "
        " (SELECT COUNT(*) FROM products p WHERE p.business_id = c.business_id AND p.is_active = 1 "
        "    AND NOT EXISTS (SELECT 1 FROM channel_listings l WHERE l.channel_id = c.id AND l.product_id = p.id)) AS unlinked "
        "FROM channels c WHERE c.business_id = ? ORDER BY c.id",
        (business_id,),
    ).fetchall()
    channels = []
    for r in rows:
        c = dict(r)
        c["config_dict"] = json.loads(r["config"] or "{}")
        c["label"] = ADAPTERS[r["kind"]].label if r["kind"] in ADAPTERS else r["kind"]
        channels.append(c)
    return channels


def sync_overview(db, business_id):
    queue = db.execute(
        "SELECT o.*, p.sku, p.name, c.display_name FROM sync_outbox o "
        "JOIN products p ON p.id = o.product_id JOIN channels c ON c.id = o.channel_id "
        "WHERE c.business_id = ? AND o.status <> 'done' "
        "ORDER BY CASE o.status WHEN 'dead' THEN 0 WHEN 'in_flight' THEN 1 ELSE 2 END, o.id LIMIT 100",
        (business_id,)).fetchall()
    audit = db.execute(
        "SELECT a.*, c.display_name FROM sync_audit a JOIN channels c ON c.id = a.channel_id "
        "WHERE c.business_id = ? ORDER BY a.id DESC LIMIT 20", (business_id,)).fetchall()
    orders = db.execute(
        "SELECT o.*, c.display_name FROM channel_orders o JOIN channels c ON c.id = o.channel_id "
        "WHERE c.business_id = ? ORDER BY o.id DESC LIMIT 10", (business_id,)).fetchall()
    listings = db.execute(
        "SELECT p.sku, p.name, p.current_inventory, c.display_name, l.last_pushed_qty, l.last_seen_qty, "
        " l.external_id FROM channel_listings l JOIN products p ON p.id = l.product_id "
        "JOIN channels c ON c.id = l.channel_id WHERE c.business_id = ? ORDER BY p.name, c.id",
        (business_id,)).fetchall()
    return {"queue": queue, "audit": audit, "orders": orders, "listings": listings}
