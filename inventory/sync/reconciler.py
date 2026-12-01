"""Drift check: compare what each channel shows with our numbers, and fix the channel.

The local database wins (design rule 4). For each mismatch:
  - a push is already pending/in flight for that pair -> skip, the fix is on its way
  - otherwise record last_seen_qty and queue a push of our quantity
"""

from ..channels import AuthError, Listing, TransientError
from ..service import enqueue_push
from .dispatcher import build_adapter, channel_with_config, mark_needs_reconnect


def reconcile_once(db, vault, transport_for, business_id=None):
    """Returns {"checked": listings compared, "drift": pushes queued}."""
    stats = {"checked": 0, "drift": 0}
    sql = "SELECT * FROM channels WHERE is_enabled = 1 AND needs_reconnect = 0"
    params = ()
    if business_id is not None:
        sql, params = sql + " AND business_id = ?", (business_id,)
    for row in db.execute(sql, params).fetchall():
        channel = channel_with_config(row)
        adapter = build_adapter(db, channel, vault, transport_for(channel))
        if not adapter.supports_fetch:
            continue
        listings = db.execute(
            "SELECT l.*, p.sku, p.current_inventory FROM channel_listings l "
            "JOIN products p ON p.id = l.product_id "
            "WHERE l.channel_id = ? AND l.external_id IS NOT NULL AND p.is_active = 1",
            (channel["id"],),
        ).fetchall()
        try:
            adapter.auth()
            seen = adapter.fetch_stock(
                [Listing(l["sku"], l["external_id"], l["external_variant_id"]) for l in listings])
        except AuthError as e:
            mark_needs_reconnect(db, channel["id"], str(e))
            continue
        except TransientError:
            continue
        with db:
            for l in listings:
                if l["external_id"] not in seen:
                    continue
                stats["checked"] += 1
                qty = seen[l["external_id"]]
                db.execute("UPDATE channel_listings SET last_seen_qty = ? WHERE id = ?", (qty, l["id"]))
                if qty == l["current_inventory"]:
                    continue
                in_progress = db.execute(
                    "SELECT 1 FROM sync_outbox WHERE channel_id = ? AND product_id = ? "
                    "AND status IN ('pending', 'in_flight')", (channel["id"], l["product_id"]),
                ).fetchone()
                if not in_progress:
                    enqueue_push(db, l["product_id"], channel["id"], l["current_inventory"])
                    stats["drift"] += 1
            db.execute("UPDATE channels SET last_reconciled_at = CURRENT_TIMESTAMP WHERE id = ?",
                       (channel["id"],))
    return stats
