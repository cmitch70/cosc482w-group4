"""Orders coming IN from channels: webhooks (Shopify) and polling (Etsy).

Each order becomes 'sale' movements through the normal write path, so it is in
the ledger and the new quantity is queued for every other channel. It also
becomes a receipt in Finances (sales + sale_items), so channel revenue shows up
next to sales typed in by hand.
"""

import json
import sqlite3

from ..channels import ADAPTERS, AuthError, ChannelAdapter, TransientError
from ..service import _write_movement
from .dispatcher import build_adapter, channel_with_config, mark_needs_reconnect


def ingest_order(db, channel, order):
    """Apply one ChannelOrder exactly once. Returns ("applied" | "duplicate", notes)."""
    notes = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        try:
            cur = db.execute("INSERT INTO channel_orders (channel_id, external_id) VALUES (?, ?)",
                             (channel["id"], order.external_id))
        except sqlite3.IntegrityError:
            # Channels resend webhooks; the UNIQUE key makes the repeat harmless.
            return "duplicate", ["already processed"]
        sold = []
        for line in order.lines:
            product = db.execute(
                "SELECT id, name, price_cents, cost_cents, current_inventory FROM products "
                "WHERE business_id = ? AND sku = ?",
                (channel["business_id"], line.sku),
            ).fetchone()
            if product is None:
                notes.append(f"{line.sku}: unknown SKU, ignored")
                continue
            # Never go below zero; an oversell is recorded so the owner can follow up.
            taken = min(line.quantity, product["current_inventory"])
            if taken < line.quantity:
                notes.append(f"{line.sku}: OVERSOLD by {line.quantity - taken}")
            if taken:
                _write_movement(db, channel["business_id"], product["id"], -taken,
                                "sale", f"channel:{channel['kind']}", None)
                notes.append(f"{line.sku}: -{taken}")
                sold.append((product, taken, line.unit_price_cents))
        if sold:
            _record_sale(db, channel, order, sold, notes)
        summary = "; ".join(notes) or "no lines"
        db.execute("UPDATE channel_orders SET summary = ? WHERE id = ?", (summary, cur.lastrowid))
        db.execute(
            "INSERT INTO sync_audit (channel_id, request_summary, http_status, response_summary) "
            "VALUES (?, ?, NULL, ?)",
            (channel["id"], f"order {order.external_id} received", summary),
        )
    return "applied", notes


def _record_sale(db, channel, order, sold, notes):
    """Write the Finances receipt. Line quantities match what left stock, so
    deleting the sale in Finances puts back exactly what the order took."""
    lines = [(product, qty, product["price_cents"] if price is None else price)
             for product, qty, price in sold]
    total = sum(qty * price for _, qty, price in lines)
    adapter = ADAPTERS.get(channel["kind"])
    label = adapter.label if adapter else channel["kind"]
    note = f"{label} order {order.external_id} ({channel['display_name']})"
    if any("OVERSOLD" in n for n in notes):
        note += " - oversold, see Sync page"
    sale_id = db.execute(
        "INSERT INTO sales (business_id, total_cents, payment_method, note) VALUES (?, ?, 'card', ?)",
        (channel["business_id"], total, note),
    ).lastrowid
    for product, qty, price in lines:
        db.execute(
            "INSERT INTO sale_items (sale_id, product_id, name, quantity, unit_price_cents, "
            "unit_cost_cents, line_total_cents) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sale_id, product["id"], product["name"], qty, price, product["cost_cents"], qty * price),
        )
    notes.append(f"Finances sale #{sale_id} ${total / 100:.2f}")


def poll_orders_once(db, vault, transport_for):
    """Ask every polling channel (e.g. Etsy) for new orders. Returns orders applied."""
    applied = 0
    channels = db.execute(
        "SELECT * FROM channels WHERE is_enabled = 1 AND needs_reconnect = 0").fetchall()
    for row in channels:
        channel = channel_with_config(row)
        adapter = build_adapter(db, channel, vault, transport_for(channel))
        if type(adapter).poll_orders is ChannelAdapter.poll_orders:
            continue   # push-style channel: orders come by webhook
        try:
            adapter.auth()
            orders, cursor = adapter.poll_orders(channel["config_dict"].get("orders_cursor"))
        except AuthError as e:
            mark_needs_reconnect(db, channel["id"], str(e))
            continue
        except TransientError:
            continue
        for order in orders:
            status, _ = ingest_order(db, channel, order)
            applied += status == "applied"
        config = dict(channel["config_dict"], orders_cursor=cursor)
        with db:
            db.execute("UPDATE channels SET config = ? WHERE id = ?", (json.dumps(config), channel["id"]))
    return applied
