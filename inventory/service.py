"""Business logic for stock. Every stock change in the app goes through here."""

import sqlite3
from decimal import Decimal, InvalidOperation

REASONS = {"receive", "sale", "adjust", "count", "return", "import"}


class InventoryError(Exception):
    """Base class for errors a route can show to the user."""


class ProductNotFound(InventoryError):
    pass


class InsufficientStock(InventoryError):
    pass


def _write_movement(db, business_id, product_id, delta, reason, source, user_id):
    """Update stock, append to the ledger, queue channel pushes.
    The caller must hold a transaction; this never commits."""
    # business_id filter: a guessed id can't reach another business's product.
    cur = db.execute(
        "UPDATE products SET current_inventory = current_inventory + ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND business_id = ?",
        (delta, product_id, business_id),
    )
    if cur.rowcount == 0:
        raise ProductNotFound(f"product {product_id} not found")

    db.execute(
        "INSERT INTO stock_movements (product_id, delta, reason, source, user_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (product_id, delta, reason, source, user_id),
    )

    qty = db.execute(
        "SELECT current_inventory FROM products WHERE id = ?", (product_id,)
    ).fetchone()["current_inventory"]

    channel_ids = [
        row["channel_id"]
        for row in db.execute(
            "SELECT l.channel_id FROM channel_listings l "
            "JOIN channels c ON c.id = l.channel_id "
            "WHERE l.product_id = ? AND c.is_enabled = 1",
            (product_id,),
        )
    ]
    for channel_id in channel_ids:
        # Collapse: drop unsent older pushes; only the newest target matters.
        db.execute(
            "DELETE FROM sync_outbox "
            "WHERE product_id = ? AND channel_id = ? AND status = 'pending'",
            (product_id, channel_id),
        )
        db.execute(
            "INSERT INTO sync_outbox (product_id, channel_id, target_qty) "
            "VALUES (?, ?, ?)",
            (product_id, channel_id, qty),
        )
    return qty


def apply_movement(db, business_id, product_id, delta, reason, source, user_id=None):
    """Change stock by `delta` and queue a sync to every channel, atomically.

    Returns the new current_inventory.
    """
    if reason not in REASONS:
        raise ValueError(f"unknown reason {reason!r}")
    if not isinstance(delta, int) or delta == 0:
        raise ValueError("delta must be a non-zero integer")

    try:
        with db:  # commit on success, roll back if anything inside raises
            return _write_movement(db, business_id, product_id, delta, reason, source, user_id)
    except sqlite3.IntegrityError as e:
        # CHECK (current_inventory >= 0) failed: oversell.
        if "current_inventory" in str(e):
            raise InsufficientStock("not enough stock for that change") from e
        raise


def count_stock(db, business_id, product_id, counted, source="ui", user_id=None):
    """Record a physical count as the difference from current stock.

    BEGIN IMMEDIATE locks before the read, so two simultaneous counts
    can't both work from a stale number.

    Returns the new current_inventory, or None if the count already matched.
    """
    if not isinstance(counted, int) or counted < 0:
        raise ValueError("counted must be a whole number >= 0")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT current_inventory FROM products WHERE id = ? AND business_id = ?",
            (product_id, business_id),
        ).fetchone()
        if row is None:
            raise ProductNotFound(f"product {product_id} not found")
        delta = counted - row["current_inventory"]
        if delta == 0:
            return None
        return _write_movement(db, business_id, product_id, delta, "count", source, user_id)


# ---------------------------------------------------------------------------
# Form parsing: text -> safe values, or InventoryError with a user-facing message.
# ---------------------------------------------------------------------------

def parse_money(text, field):
    """'12.5' -> 1250 cents. Decimal, not float, to avoid rounding."""
    try:
        value = Decimal((text or "").strip() or "0")
    except InvalidOperation:
        raise InventoryError(f"{field} must be a number like 12.50") from None
    if not value.is_finite() or value < 0:
        raise InventoryError(f"{field} can't be negative")
    if value != value.quantize(Decimal("0.01")):
        raise InventoryError(f"{field} can have at most 2 decimal places")
    return int(value * 100)


def parse_int(text, field, minimum=None):
    try:
        value = int((text or "").strip())
    except ValueError:
        raise InventoryError(f"{field} must be a whole number") from None
    if minimum is not None and value < minimum:
        raise InventoryError(f"{field} must be at least {minimum}")
    return value


def _required(text, field):
    value = (text or "").strip()
    if not value:
        raise InventoryError(f"{field} is required")
    return value


def normalise_sku(text):
    """' mug-01 ' -> 'MUG-01'. Every SKU input (form, CSV, POS, channel order)
    goes through here so case variants can't become separate products."""
    return _required(text, "SKU").upper()


# ---------------------------------------------------------------------------
# Products. Every query is scoped by business_id.
# ---------------------------------------------------------------------------

def list_products(db, business_id, search="", low_only=False, include_archived=False):
    sql = "SELECT * FROM products WHERE business_id = ?"
    params = [business_id]
    if not include_archived:
        sql += " AND is_active = 1"
    if search:
        # Parameterised to prevent SQL injection.
        sql += " AND (sku LIKE ? OR name LIKE ?)"
        params += [f"%{search}%", f"%{search}%"]
    if low_only:
        sql += " AND current_inventory <= reorder_point"
    sql += " ORDER BY name COLLATE NOCASE"
    return db.execute(sql, params).fetchall()


def get_product(db, business_id, product_id):
    return db.execute(
        "SELECT * FROM products WHERE id = ? AND business_id = ?", (product_id, business_id)
    ).fetchone()


def _product_fields(form):
    return {
        "name": _required(form.get("name"), "Name"),
        "price_cents": parse_money(form.get("price"), "Price"),
        "cost_cents": parse_money(form.get("cost"), "Cost"),
        "reorder_point": parse_int(form.get("reorder_point") or "0", "Reorder point", minimum=0),
    }


def create_product(db, business_id, form):
    """Create a product at 0 stock; first stock is a 'receive' movement in the ledger."""
    sku = normalise_sku(form.get("sku"))
    fields = _product_fields(form)
    try:
        with db:
            cur = db.execute(
                "INSERT INTO products (business_id, sku, name, price_cents, cost_cents, reorder_point) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (business_id, sku, fields["name"], fields["price_cents"],
                 fields["cost_cents"], fields["reorder_point"]),
            )
    except sqlite3.IntegrityError:
        raise InventoryError(f"SKU {sku!r} already exists") from None
    return cur.lastrowid


def update_product(db, business_id, product_id, form):
    """Edit details. Not SKU (channels match on it) or current_inventory
    (changes only via apply_movement)."""
    fields = _product_fields(form)
    is_active = 1 if form.get("is_active") else 0
    with db:
        db.execute(
            "UPDATE products SET name = ?, price_cents = ?, cost_cents = ?, reorder_point = ?, "
            "is_active = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND business_id = ?",
            (fields["name"], fields["price_cents"], fields["cost_cents"],
             fields["reorder_point"], is_active, product_id, business_id),
        )


def has_history(db, product_id):
    """True if the product has stock movements or sync work (archive-only from then)."""
    return db.execute(
        "SELECT EXISTS (SELECT 1 FROM stock_movements WHERE product_id = ?) "
        "    OR EXISTS (SELECT 1 FROM sync_outbox WHERE product_id = ?)",
        (product_id, product_id),
    ).fetchone()[0] == 1


def delete_product(db, business_id, product_id):
    """Delete a never-used product (e.g. a typo'd SKU). Returns its name.

    Refused if it has history, so the ledger never points at nothing.
    """
    with db:
        # Lock before checking so no movement lands between check and DELETE.
        db.execute("BEGIN IMMEDIATE")
        product = get_product(db, business_id, product_id)
        if product is None:
            raise ProductNotFound(f"product {product_id} not found")
        if has_history(db, product_id):
            raise InventoryError(
                f"{product['name']} has stock history, so it can't be deleted. "
                "Untick Active to archive it instead."
            )
        # Listings are configuration, not history.
        db.execute("DELETE FROM channel_listings WHERE product_id = ?", (product_id,))
        db.execute("DELETE FROM products WHERE id = ? AND business_id = ?", (product_id, business_id))
    return product["name"]


def product_to_form(product):
    """Turn a stored product back into the text a form field shows."""
    return {
        "sku": product["sku"],
        "name": product["name"],
        "price": f"{product['price_cents'] / 100:.2f}",
        "cost": f"{product['cost_cents'] / 100:.2f}",
        "reorder_point": str(product["reorder_point"]),
        "is_active": product["is_active"],
    }


ADJUST_MODES = ("receive", "adjust", "count")


def adjust_stock(db, business_id, product, mode, amount_text, source="ui", user_id=None):
    """Translate the adjust form into one apply_movement call.

    receive: amount arrived (+n)      adjust: signed correction (+/-n)
    count:   amount is what's on the shelf; we record the difference.
    Returns the new current_inventory, or None if a count already matched.
    """
    if mode == "receive":
        delta = parse_int(amount_text, "Quantity received", minimum=1)
    elif mode == "adjust":
        delta = parse_int(amount_text, "Adjustment")
        if delta == 0:
            raise InventoryError("Adjustment can't be 0")
    elif mode == "count":
        counted = parse_int(amount_text, "Counted quantity", minimum=0)
        return count_stock(db, business_id, product["id"], counted, source, user_id)
    else:
        raise InventoryError("Choose receive, adjust or count")
    return apply_movement(db, business_id, product["id"], delta, mode, source, user_id)


def movement_history(db, business_id, product_id):
    return db.execute(
        "SELECT m.* FROM stock_movements m JOIN products p ON p.id = m.product_id "
        "WHERE m.product_id = ? AND p.business_id = ? ORDER BY m.id DESC",
        (product_id, business_id),
    ).fetchall()


# ---------------------------------------------------------------------------
# Dashboard summary (feeds the HTML card and the JSON API).
# ---------------------------------------------------------------------------

def inventory_summary(db, business_id, low_limit=5):
    totals = db.execute(
        "SELECT COUNT(*) AS products, "
        "       COALESCE(SUM(current_inventory), 0) AS units, "
        "       COALESCE(SUM(current_inventory * cost_cents), 0) AS value_cents, "
        "       COALESCE(SUM(current_inventory <= reorder_point), 0) AS low_count "
        "FROM products WHERE business_id = ? AND is_active = 1",
        (business_id,),
    ).fetchone()
    low_items = db.execute(
        "SELECT id, sku, name, current_inventory, reorder_point FROM products "
        "WHERE business_id = ? AND is_active = 1 AND current_inventory <= reorder_point "
        "ORDER BY current_inventory - reorder_point, name LIMIT ?",
        (business_id, low_limit),
    ).fetchall()
    sync = db.execute(
        "SELECT COALESCE(SUM(o.status IN ('pending', 'in_flight')), 0) AS pending, "
        "       COALESCE(SUM(o.status = 'dead'), 0) AS errors "
        "FROM sync_outbox o JOIN channels c ON c.id = o.channel_id "
        "WHERE c.business_id = ?",
        (business_id,),
    ).fetchone()
    return {
        "products": totals["products"],
        "units": totals["units"],
        "stock_value_cents": totals["value_cents"],
        "low_stock_count": totals["low_count"],
        "low_stock": [dict(row) for row in low_items],
        "sync_pending": sync["pending"],
        "sync_errors": sync["errors"],
    }
