"""Drains sync_outbox: pushes each queued target quantity to its channel.

Outbox states (design doc):
  pending --claim--> in_flight --2xx--> done
  in_flight --429/5xx/network, attempts < 6--> pending, retried later with backoff
  in_flight --other 4xx, or 6th failure--> dead (shown on the Sync page with Retry)
  in_flight for > 5 minutes at start-up (worker crashed) --> pending
Channel calls happen here, never inside a web request.
"""

import json
from datetime import datetime, timedelta, timezone
from itertools import groupby

from ..channels import ADAPTERS, AuthError, Listing, ListingNotFound, PushResult, TransientError

MAX_ATTEMPTS = 6
STUCK_AFTER = timedelta(minutes=5)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ts(moment):
    """SQLite's CURRENT_TIMESTAMP format, so text comparison orders correctly."""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def channel_with_config(row):
    channel = dict(row)
    channel["config_dict"] = json.loads(row["config"] or "{}")
    return channel


def load_channel(db, channel_id):
    row = db.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return channel_with_config(row) if row else None


def build_adapter(db, channel, vault, transport):
    def save_secrets(secrets):
        with db:
            vault.put(db, channel["id"], secrets)
    return ADAPTERS[channel["kind"]](channel, vault.get(db, channel["id"]), transport, save_secrets)


def mark_needs_reconnect(db, channel_id, error):
    with db:
        db.execute("UPDATE channels SET needs_reconnect = 1, last_error = ? WHERE id = ?",
                   (error, channel_id))


def recover_stuck(db, now=None):
    """Rows left in_flight by a crashed worker go back to pending."""
    cutoff = ts((now or utcnow()) - STUCK_AFTER)
    with db:
        return db.execute(
            "UPDATE sync_outbox SET status = 'pending' WHERE status = 'in_flight' AND next_attempt_at <= ?",
            (cutoff,),
        ).rowcount


def _claim(db, row_id, now):
    # The WHERE status='pending' guard means two workers can't both claim a row.
    # next_attempt_at doubles as "claimed at" so recover_stuck can spot stale claims.
    with db:
        return db.execute(
            "UPDATE sync_outbox SET status = 'in_flight', attempts = attempts + 1, next_attempt_at = ? "
            "WHERE id = ? AND status = 'pending'", (ts(now), row_id),
        ).rowcount == 1


def _listing(db, row):
    return db.execute(
        "SELECT * FROM channel_listings WHERE channel_id = ? AND product_id = ?",
        (row["channel_id"], row["product_id"]),
    ).fetchone()


def _finish(db, row, attempts, result, now, backoff_base):
    with db:
        db.execute(
            "INSERT INTO sync_audit (outbox_id, channel_id, request_summary, http_status, response_summary) "
            "VALUES (?, ?, ?, ?, ?)",
            (row["id"], row["channel_id"], f"set {row['sku']} to {row['target_qty']}",
             result.status, result.summary if result.ok else (result.error or result.summary)),
        )
        if result.ok:
            db.execute("UPDATE sync_outbox SET status = 'done', last_error = NULL WHERE id = ?", (row["id"],))
            # An older dead row for the same pair is now obsolete: the channel is correct.
            db.execute("UPDATE sync_outbox SET status = 'done', last_error = 'superseded by a newer push' "
                       "WHERE channel_id = ? AND product_id = ? AND status = 'dead' AND id < ?",
                       (row["channel_id"], row["product_id"], row["id"]))
            db.execute("UPDATE channel_listings SET last_pushed_qty = ? WHERE channel_id = ? AND product_id = ?",
                       (row["target_qty"], row["channel_id"], row["product_id"]))
            db.execute("UPDATE channels SET last_error = NULL WHERE id = ?", (row["channel_id"],))
            return "done"
        if result.retryable and attempts < MAX_ATTEMPTS:
            delay = result.retry_after or backoff_base * 2 ** (attempts - 1)
            db.execute("UPDATE sync_outbox SET status = 'pending', next_attempt_at = ?, last_error = ? WHERE id = ?",
                       (ts(now + timedelta(seconds=delay)), result.error, row["id"]))
            status = "retry"
        else:
            db.execute("UPDATE sync_outbox SET status = 'dead', last_error = ? WHERE id = ?",
                       (result.error, row["id"]))
            status = "dead"
        db.execute("UPDATE channels SET last_error = ? WHERE id = ?", (result.error, row["channel_id"]))
        return status


def dispatch_once(db, vault, transport_for, limiter=None, now=None, backoff_base=30, limit=200):
    """One pass over ready outbox rows. Returns counts by outcome."""
    now = now or utcnow()
    stats = {"done": 0, "retry": 0, "dead": 0, "skipped": 0}
    rows = db.execute(
        "SELECT o.*, p.sku FROM sync_outbox o "
        "JOIN products p ON p.id = o.product_id "
        "JOIN channels c ON c.id = o.channel_id "
        "WHERE o.status = 'pending' AND o.next_attempt_at <= ? "
        "  AND c.is_enabled = 1 AND c.needs_reconnect = 0 "
        "ORDER BY o.channel_id, o.id LIMIT ?",
        (ts(now), limit),
    ).fetchall()

    # One group per channel, so a broken Etsy never holds up Shopify.
    for channel_id, batch in groupby(rows, key=lambda r: r["channel_id"]):
        channel = load_channel(db, channel_id)
        adapter = build_adapter(db, channel, vault, transport_for(channel))
        try:
            adapter.auth()
        except AuthError as e:
            mark_needs_reconnect(db, channel_id, str(e))
            continue
        for row in batch:
            if not _claim(db, row["id"], now):
                stats["skipped"] += 1   # someone else took it
                continue
            attempts = row["attempts"] + 1
            if limiter:
                limiter.wait(channel_id, adapter.requests_per_second)
            try:
                result = _push(db, adapter, row)
            except AuthError as e:
                # Not the row's fault: put it back without spending an attempt.
                with db:
                    db.execute("UPDATE sync_outbox SET status = 'pending', attempts = attempts - 1 WHERE id = ?",
                               (row["id"],))
                mark_needs_reconnect(db, channel_id, str(e))
                break
            except Exception as e:  # an adapter bug must not kill the worker
                result = PushResult(ok=False, retryable=True, error=f"{type(e).__name__}: {e}")
            stats[_finish(db, row, attempts, result, now, backoff_base)] += 1
    return stats


def _push(db, adapter, row):
    listing = _listing(db, row)
    if listing is None:
        return PushResult(ok=False, error="product is no longer linked to this channel")
    external_id, variant_id = listing["external_id"], listing["external_variant_id"]
    if not external_id:
        try:
            external_id, variant_id = adapter.resolve_listing(row["sku"])
        except ListingNotFound as e:
            return PushResult(ok=False, error=str(e), summary="listing lookup failed")
        except TransientError as e:
            return PushResult(ok=False, retryable=True, error=str(e), summary="listing lookup failed")
        with db:
            db.execute("UPDATE channel_listings SET external_id = ?, external_variant_id = ? WHERE id = ?",
                       (external_id, variant_id, listing["id"]))
    return adapter.push_stock(Listing(row["sku"], external_id, variant_id), row["target_qty"])


def retry_dead(db, business_id, outbox_id):
    """Owner clicked Retry: dead -> pending with attempts reset. True if found."""
    with db:
        return db.execute(
            "UPDATE sync_outbox SET status = 'pending', attempts = 0, next_attempt_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = 'dead' AND channel_id IN (SELECT id FROM channels WHERE business_id = ?)",
            (outbox_id, business_id),
        ).rowcount == 1
