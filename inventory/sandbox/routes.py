"""Sandbox pages (the storefront you click in the demo) and API endpoints
(the imitation Shopify / Etsy / custom-site APIs our adapters call)."""

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for

from ..channels.custom_site import sign
from ..channels.http import WsgiTransport
from ..db import get_db
from . import sandbox_bp, service


def _store(store_id, kind=None):
    store = service.get_store(get_db(), store_id)
    if store is None or (kind and store["kind"] != kind):
        abort(404)
    return store


def _reply(store, status, payload, detail="", quiet=False):
    if not quiet:   # quiet: routine polls that would bury the interesting calls
        service.log(get_db(), store["id"], request.method, request.path, status, detail)
    response = jsonify(payload)
    response.status_code = status
    if status == 503:
        response.headers["Retry-After"] = "10"
    return response


def _wake_worker():
    worker = current_app.extensions.get("inventory_worker")
    if worker:
        worker.wake()


# =============================================================================
# Storefront pages
# =============================================================================

@sandbox_bp.get("/")
def index():
    stores = get_db().execute("SELECT * FROM sandbox_stores ORDER BY id").fetchall()
    return render_template("sandbox/index.html", stores=stores)


@sandbox_bp.get("/<int:store_id>/")
def store_page(store_id):
    db = get_db()
    store = _store(store_id)
    return render_template(
        "sandbox/store.html", store=store,
        listings=db.execute("SELECT * FROM sandbox_listings WHERE store_id = ? ORDER BY title",
                            (store_id,)).fetchall(),
        orders=db.execute("SELECT * FROM sandbox_orders WHERE store_id = ? ORDER BY id DESC LIMIT 8",
                          (store_id,)).fetchall(),
        calls=db.execute("SELECT * FROM sandbox_log WHERE store_id = ? ORDER BY id DESC LIMIT 12",
                         (store_id,)).fetchall(),
    )


@sandbox_bp.post("/<int:store_id>/buy/<int:listing_id>")
def buy(store_id, listing_id):
    store = _store(store_id)
    if store["kind"] == "custom":
        abort(404)
    quantity = request.form.get("quantity", 1, type=int) or 1
    try:
        order_id, listing = service.buy(get_db(), store_id, listing_id, quantity)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for(".store_page", store_id=store_id))
    if store["kind"] == "shopify" and store["receiver_url"]:
        status = _deliver_shopify_webhook(store, order_id, listing, quantity)
        flash(f"Order placed. Shopify sent an orders/create webhook (your app answered {status}).", "success")
    else:
        flash("Order placed. Etsy has no order webhook: the app will find it on its next poll.", "success")
    _wake_worker()
    return redirect(url_for(".store_page", store_id=store_id))


def _deliver_shopify_webhook(store, order_id, listing, quantity):
    body = json.dumps({"id": 820000 + order_id, "line_items": [
        {"sku": listing["sku"], "title": listing["title"], "quantity": quantity,
         "price": f"{listing['price_cents'] / 100:.2f}"}]}).encode()
    signature = base64.b64encode(
        hmac.new(store["webhook_secret"].encode(), body, hashlib.sha256).digest()).decode()
    response = WsgiTransport(current_app._get_current_object()).request(
        "POST", store["receiver_url"], data=body, headers={
            "Content-Type": "application/json",
            "X-Shopify-Topic": "orders/create",
            "X-Shopify-Hmac-Sha256": signature,
            "X-Shopify-Webhook-Id": str(uuid.uuid4()),
        })
    service.log(get_db(), store["id"], "WEBHOOK", store["receiver_url"], response.status,
                f"orders/create for {listing['sku']} x{quantity}")
    return response.status


@sandbox_bp.post("/<int:store_id>/listings/<int:listing_id>/quantity")
def set_quantity(store_id, listing_id):
    """Simulate someone editing stock by hand on the channel (drift)."""
    _store(store_id)
    quantity = max(0, request.form.get("quantity", 0, type=int))
    db = get_db()
    with db:
        db.execute("UPDATE sandbox_listings SET quantity = ? WHERE id = ? AND store_id = ?",
                   (quantity, listing_id, store_id))
    flash(f"Quantity changed to {quantity} on the channel only. Run a reconcile to catch the drift.", "info")
    return redirect(url_for(".store_page", store_id=store_id))


@sandbox_bp.post("/<int:store_id>/listings")
def add_listing(store_id):
    _store(store_id)
    sku = (request.form.get("sku") or "").strip().upper()
    title = (request.form.get("title") or "").strip() or sku
    try:
        # Real marketplaces won't list a product without a price (Etsy rejects 0).
        price_cents = round(float((request.form.get("price") or "").strip().lstrip("$")) * 100)
    except ValueError:
        price_cents = 0
    if not sku:
        flash("SKU is required.", "error")
    elif price_cents <= 0:
        flash("Price must be more than 0.", "error")
    else:
        db = get_db()
        with db:
            db.execute("INSERT OR IGNORE INTO sandbox_listings (store_id, sku, title, price_cents) "
                       "VALUES (?, ?, ?, ?)", (store_id, sku, title, price_cents))
        flash(f"Listed {sku}. Retry its failed push on the Sync page.", "success")
    return redirect(url_for(".store_page", store_id=store_id))


@sandbox_bp.post("/<int:store_id>/outage")
def toggle_outage(store_id):
    store = _store(store_id)
    db = get_db()
    with db:
        db.execute("UPDATE sandbox_stores SET outage = 1 - outage WHERE id = ?", (store_id,))
    flash("Outage OFF: API is healthy again." if store["outage"] else
          "Outage ON: every API call now gets 503 Service Unavailable.", "info")
    return redirect(url_for(".store_page", store_id=store_id))


@sandbox_bp.post("/<int:store_id>/revoke")
def revoke(store_id):
    _store(store_id)
    db = get_db()
    with db:
        db.execute("UPDATE sandbox_stores SET token = ?, refresh_token = ? WHERE id = ?",
                   (secrets.token_urlsafe(24), secrets.token_urlsafe(24), store_id))
    flash("Access revoked: the app's saved token no longer works.", "info")
    return redirect(url_for(".store_page", store_id=store_id))


# =============================================================================
# Shopify GraphQL Admin API (only what ShopifyAdapter uses)
# =============================================================================

def _gid_id(gid):
    try:
        return int(str(gid).rsplit("/", 1)[-1])
    except ValueError:
        return None


@sandbox_bp.post("/shopify/<int:store_id>/admin/api/<version>/graphql.json")
def shopify_graphql(store_id, version):
    store = _store(store_id, "shopify")
    if store["outage"]:
        return _reply(store, 503, {"errors": "Service Unavailable"}, "outage")
    if not hmac.compare_digest(request.headers.get("X-Shopify-Access-Token", ""), store["token"]):
        return _reply(store, 401, {"errors": "[API] Invalid API key or access token"}, "bad token")
    body = request.get_json(silent=True) or {}
    query, variables = body.get("query", ""), body.get("variables") or {}
    db = get_db()

    if "inventorySetQuantities" in query:
        data = variables.get("input", {})
        errors, changed = [], []
        for q in data.get("quantities", []):
            listing = db.execute("SELECT * FROM sandbox_listings WHERE id = ? AND store_id = ?",
                                 (_gid_id(q.get("inventoryItemId")), store_id)).fetchone()
            if listing is None or _gid_id(q.get("locationId")) != store_id:
                errors.append({"field": ["input", "quantities"], "message": "The specified inventory item could not be found."})
            elif not isinstance(q.get("quantity"), int) or q["quantity"] < 0:
                errors.append({"field": ["input", "quantities"], "message": "Quantity must be a whole number."})
            else:
                changed.append((q["quantity"], listing["id"], listing["sku"]))
        if not errors:
            with db:
                for qty, listing_id, _ in changed:
                    db.execute("UPDATE sandbox_listings SET quantity = ? WHERE id = ?", (qty, listing_id))
        detail = ", ".join(f"{sku} = {qty}" for qty, _, sku in changed) if not errors else errors[0]["message"]
        return _reply(store, 200, {"data": {"inventorySetQuantities": {"userErrors": errors}}},
                      f"inventorySetQuantities: {detail}")

    if "productVariants" in query:
        sku = str(variables.get("q", "")).removeprefix("sku:").upper()
        listing = db.execute("SELECT * FROM sandbox_listings WHERE store_id = ? AND sku = ?",
                             (store_id, sku)).fetchone()
        edges = [] if listing is None else [{"node": {
            "id": f"gid://shopify/ProductVariant/{listing['id']}", "sku": listing["sku"],
            "inventoryItem": {"id": f"gid://shopify/InventoryItem/{listing['id']}"}}}]
        return _reply(store, 200, {"data": {"productVariants": {"edges": edges}}},
                      f"find variant {sku}: {'found' if edges else 'not found'}")

    if "nodes(" in query:
        nodes = []
        for gid in variables.get("ids", []):
            listing = db.execute("SELECT * FROM sandbox_listings WHERE id = ? AND store_id = ?",
                                 (_gid_id(gid), store_id)).fetchone()
            nodes.append(None if listing is None else {"id": gid, "inventoryLevel": {
                "quantities": [{"name": "available", "quantity": listing["quantity"]}]}})
        return _reply(store, 200, {"data": {"nodes": nodes}}, f"read levels for {len(nodes)} items")

    return _reply(store, 200, {"errors": [{"message": "Sandbox does not support this query"}]}, "unsupported")


# =============================================================================
# Etsy Open API v3 (only what EtsyAdapter uses)
# =============================================================================

def _etsy_inventory(listing):
    return {
        "products": [{
            "product_id": listing["id"] * 10, "sku": listing["sku"], "is_deleted": False,
            "property_values": [],
            "offerings": [{
                "offering_id": listing["id"] * 100, "quantity": listing["quantity"],
                "is_enabled": True, "is_deleted": False,
                "price": {"amount": listing["price_cents"], "divisor": 100, "currency_code": "USD"},
            }],
        }],
        "price_on_property": [], "quantity_on_property": [], "sku_on_property": [],
    }


def _etsy_guard(store):
    if store["outage"]:
        return _reply(store, 503, {"error": "Service Unavailable"}, "outage")
    bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if request.headers.get("x-api-key") != store["api_key"] or not hmac.compare_digest(bearer, store["token"]):
        return _reply(store, 401, {"error": "invalid_token"}, "bad token")
    return None


@sandbox_bp.get("/etsy/<int:store_id>/v3/application/shops/<int:shop_id>/listings")
def etsy_shop_listings(store_id, shop_id):
    store = _store(store_id, "etsy")
    if (denied := _etsy_guard(store)) is not None:
        return denied
    offset, limit = request.args.get("offset", 0, type=int), request.args.get("limit", 25, type=int)
    rows = get_db().execute("SELECT * FROM sandbox_listings WHERE store_id = ? ORDER BY id",
                            (store_id,)).fetchall()
    page = rows[offset:offset + limit]
    results = [{"listing_id": r["id"], "title": r["title"], "inventory": _etsy_inventory(r)} for r in page]
    return _reply(store, 200, {"count": len(rows), "results": results}, f"list {len(page)} listings")


@sandbox_bp.route("/etsy/<int:store_id>/v3/application/listings/<int:listing_id>/inventory",
                  methods=["GET", "PUT"])
def etsy_listing_inventory(store_id, listing_id):
    store = _store(store_id, "etsy")
    if (denied := _etsy_guard(store)) is not None:
        return denied
    db = get_db()
    listing = db.execute("SELECT * FROM sandbox_listings WHERE id = ? AND store_id = ?",
                         (listing_id, store_id)).fetchone()
    if listing is None:
        return _reply(store, 404, {"error": "Listing not found"}, f"listing {listing_id} missing")
    if request.method == "GET":
        return _reply(store, 200, _etsy_inventory(listing), f"read {listing['sku']}")

    products = (request.get_json(silent=True) or {}).get("products")
    # Like Etsy: the body replaces the whole inventory, so it must be complete and valid.
    if not products or any(not p.get("offerings") for p in products):
        return _reply(store, 400, {"error": "products and offerings are required"}, "rejected partial body")
    product = next((p for p in products if (p.get("sku") or "").upper() == listing["sku"]), None)
    if product is None:
        return _reply(store, 400, {"error": "PUT would delete this listing's SKU"}, "rejected: SKU missing")
    offering = product["offerings"][0]
    quantity, price = offering.get("quantity"), offering.get("price")
    if not isinstance(quantity, int) or not 0 <= quantity <= 999:
        return _reply(store, 400, {"error": "quantity must be 0-999"}, "rejected quantity")
    if not isinstance(price, (int, float)) or price <= 0:
        return _reply(store, 400, {"error": "price must be a positive number"}, "rejected price")
    with db:
        db.execute("UPDATE sandbox_listings SET quantity = ?, price_cents = ? WHERE id = ?",
                   (quantity, round(price * 100), listing_id))
    return _reply(store, 200, _etsy_inventory({**dict(listing), "quantity": quantity}),
                  f"PUT inventory: {listing['sku']} = {quantity}")


@sandbox_bp.get("/etsy/<int:store_id>/v3/application/shops/<int:shop_id>/receipts")
def etsy_receipts(store_id, shop_id):
    store = _store(store_id, "etsy")
    if (denied := _etsy_guard(store)) is not None:
        return denied
    since = request.args.get("min_created", 0, type=int)
    rows = get_db().execute(
        "SELECT o.*, l.price_cents FROM sandbox_orders o "
        "LEFT JOIN sandbox_listings l ON l.store_id = o.store_id AND l.sku = o.sku "
        "WHERE o.store_id = ? AND o.created_ts >= ? ORDER BY o.id",
        (store_id, since)).fetchall()
    results = [{"receipt_id": 3100000 + r["id"], "created_timestamp": r["created_ts"],
                "transactions": [{"sku": r["sku"], "quantity": r["quantity"],
                                  "price": {"amount": r["price_cents"] or 0, "divisor": 100,
                                            "currency_code": "USD"}}]} for r in rows]
    return _reply(store, 200, {"count": len(results), "results": results},
                  f"poll found {len(results)} receipt(s)", quiet=not results)


@sandbox_bp.post("/etsy/<int:store_id>/v3/public/oauth/token")
def etsy_token(store_id):
    store = _store(store_id, "etsy")
    if (request.form.get("grant_type") != "refresh_token"
            or not hmac.compare_digest(request.form.get("refresh_token", ""), store["refresh_token"])):
        return _reply(store, 400, {"error": "invalid_grant"}, "refresh refused")
    token, refresh = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    db = get_db()
    with db:
        db.execute("UPDATE sandbox_stores SET token = ?, refresh_token = ? WHERE id = ?", (token, refresh, store_id))
    return _reply(store, 200, {"access_token": token, "refresh_token": refresh,
                               "token_type": "Bearer", "expires_in": 3600}, "token refreshed")


# =============================================================================
# Custom site receiver (the contract in channels/custom_site.py)
# =============================================================================

@sandbox_bp.post("/custom/<int:store_id>/stock")
def custom_stock(store_id):
    store = _store(store_id, "custom")
    if store["outage"]:
        return _reply(store, 503, {"error": "down"}, "outage")
    stamp = request.headers.get("X-Inventory-Timestamp", "")
    body = request.get_data()
    if not stamp.isdigit() or abs(time.time() - int(stamp)) > 300:
        return _reply(store, 401, {"error": "stale or missing timestamp"}, "rejected: replay window")
    if not hmac.compare_digest(sign(store["webhook_secret"], int(stamp), body),
                               request.headers.get("X-Inventory-Signature", "")):
        return _reply(store, 401, {"error": "bad signature"}, "rejected: bad signature")
    data = json.loads(body)
    db = get_db()
    with db:
        changed = db.execute("UPDATE sandbox_listings SET quantity = ? WHERE store_id = ? AND sku = ?",
                             (data["qty"], store_id, data["sku"])).rowcount
    if not changed:
        return _reply(store, 404, {"error": "unknown sku"}, f"unknown SKU {data['sku']}")
    return _reply(store, 200, {"ok": True}, f"{data['sku']} = {data['qty']} (signature verified)")
