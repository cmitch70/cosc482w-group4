"""Channel sync: dispatcher state machine (FakeChannel), the vault and rate limiter,
and every adapter end to end against the demo sandbox."""

import base64
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from datetime import timedelta

from cryptography.fernet import Fernet

from app import create_app
from inventory import service
from inventory.channels import AuthError, PushResult
from inventory.channels.fake import FakeChannel
from inventory.channels.http import WsgiTransport
from inventory.db import connect
from inventory.sync import manage
from inventory.sync.dispatcher import dispatch_once, recover_stuck, retry_dead, utcnow, ts
from inventory.sync.orders import poll_orders_once
from inventory.sync.ratelimit import RateLimiter
from inventory.sync.reconciler import reconcile_once
from inventory.sync.vault import Vault


class SyncTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = create_app({
            "TESTING": True, "WTF_CSRF_ENABLED": False,
            "DATABASE": os.path.join(self.tmp.name, "test.db"),
            "INVENTORY_VAULT_KEY": Fernet.generate_key(),
        })
        self.client = self.app.test_client()
        self.db = connect(self.app.config["DATABASE"])
        with self.db:
            self.db.execute("INSERT INTO businesses (id, name, type) VALUES (1, 'Shop', 'retail')")
            self.db.execute("INSERT INTO businesses (id, name, type) VALUES (2, 'Salon', 'service')")
        self.mug = self.product("MUG-01", "Mug", stock=10)
        self.vault = self.app.extensions["inventory_vault"]
        FakeChannel.reset()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def product(self, sku, name, stock):
        pid = service.create_product(self.db, 1, {"sku": sku, "name": name, "price": "12.50", "cost": "4"})
        if stock:
            service.apply_movement(self.db, 1, pid, stock, "receive", "ui")
        return pid

    def transport_for(self, channel):
        return WsgiTransport(self.app)

    def dispatch(self, now=None):
        return dispatch_once(self.db, self.vault, self.transport_for, now=now)

    def stock(self, pid):
        return self.db.execute("SELECT current_inventory FROM products WHERE id = ?", (pid,)).fetchone()[0]

    def outbox(self):
        return self.db.execute("SELECT * FROM sync_outbox ORDER BY id").fetchall()


# ---------------------------------------------------------------------------
# Dispatcher state machine with the in-memory FakeChannel
# ---------------------------------------------------------------------------

class DispatcherTests(SyncTestBase):
    def setUp(self):
        super().setUp()
        with self.db:
            self.channel_id = manage._insert_channel(
                self.db, self.vault, 1, "fake", "Fake", {}, {"token": "x"})

    def test_connecting_queues_current_quantity_and_push_marks_done(self):
        self.assertEqual(self.dispatch()["done"], 1)
        self.assertEqual(FakeChannel.stock[(self.channel_id, "MUG-01")], 10)
        row = self.outbox()[0]
        self.assertEqual(row["status"], "done")
        listing = self.db.execute("SELECT * FROM channel_listings").fetchone()
        self.assertEqual((listing["external_id"], listing["last_pushed_qty"]), ("fake-MUG-01", 10))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sync_audit").fetchone()[0], 1)

    def test_stock_change_reaches_channel(self):
        self.dispatch()
        service.apply_movement(self.db, 1, self.mug, -3, "sale", "pos")
        self.dispatch()
        self.assertEqual(FakeChannel.stock[(self.channel_id, "MUG-01")], 7)

    def test_retryable_failure_backs_off_then_dies_after_six_attempts(self):
        now = utcnow()
        FakeChannel.next_results = [PushResult(ok=False, retryable=True, error="HTTP 503")] * 6
        self.dispatch(now)
        row = self.outbox()[0]
        self.assertEqual((row["status"], row["attempts"]), ("pending", 1))
        self.assertEqual(row["next_attempt_at"], ts(now + timedelta(seconds=30)))
        self.assertEqual(self.dispatch(now)["done"], 0)          # not ready yet: backing off
        for _ in range(5):
            now += timedelta(hours=1)
            self.dispatch(now)
        row = self.outbox()[0]
        self.assertEqual((row["status"], row["attempts"]), ("dead", 6))

    def test_channel_retry_after_is_respected(self):
        now = utcnow()
        FakeChannel.next_results = [PushResult(ok=False, retryable=True, retry_after=120, error="429")]
        self.dispatch(now)
        self.assertEqual(self.outbox()[0]["next_attempt_at"], ts(now + timedelta(seconds=120)))

    def test_client_error_is_dead_at_once_and_owner_can_retry(self):
        FakeChannel.next_results = [PushResult(ok=False, retryable=False, error="HTTP 422")]
        self.assertEqual(self.dispatch()["dead"], 1)
        row = self.outbox()[0]
        self.assertEqual(row["last_error"], "HTTP 422")
        self.assertTrue(retry_dead(self.db, 1, row["id"]))
        self.assertFalse(retry_dead(self.db, 3, row["id"]))     # another business can't
        self.assertEqual(self.dispatch()["done"], 1)

    def test_unknown_sku_on_channel_is_a_dead_letter(self):
        FakeChannel.missing_skus = {"MUG-01"}
        self.dispatch()
        self.assertIn("no fake listing", self.outbox()[0]["last_error"])

    def test_auth_error_flags_channel_and_keeps_the_row(self):
        FakeChannel.next_results = [AuthError("HTTP 401")]
        self.dispatch()
        row = self.outbox()[0]
        self.assertEqual((row["status"], row["attempts"]), ("pending", 0))
        channel = self.db.execute("SELECT * FROM channels").fetchone()
        self.assertEqual(channel["needs_reconnect"], 1)
        self.assertEqual(self.dispatch()["done"], 0)            # paused until reconnect

    def test_newer_success_supersedes_old_dead_row(self):
        FakeChannel.next_results = [PushResult(ok=False, error="HTTP 422")]
        self.dispatch()
        service.apply_movement(self.db, 1, self.mug, 1, "receive", "ui")
        self.dispatch()
        self.assertEqual([r["status"] for r in self.outbox()], ["done", "done"])

    def test_stuck_in_flight_rows_are_recovered(self):
        with self.db:
            self.db.execute("UPDATE sync_outbox SET status = 'in_flight', next_attempt_at = ?",
                            (ts(utcnow() - timedelta(minutes=10)),))
        self.assertEqual(recover_stuck(self.db), 1)
        self.assertEqual(self.outbox()[0]["status"], "pending")

    def test_paused_channel_is_skipped(self):
        manage.set_enabled(self.db, 1, self.channel_id, False)
        self.assertEqual(self.dispatch()["done"], 0)


class VaultAndLimiterTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.db.execute("CREATE TABLE credentials (id INTEGER PRIMARY KEY, channel_id INTEGER, "
                        "ciphertext BLOB, expires_at TEXT)")

    def tearDown(self):
        self.db.close()

    def test_secrets_round_trip_and_are_not_stored_in_plain_text(self):
        vault = Vault(Vault.generate_key())
        vault.put(self.db, 1, {"access_token": "shpat_SECRET"})
        raw = self.db.execute("SELECT ciphertext FROM credentials").fetchone()[0]
        self.assertNotIn(b"shpat_SECRET", raw)
        self.assertEqual(vault.get(self.db, 1), {"access_token": "shpat_SECRET"})

    def test_wrong_key_reads_as_not_connected(self):
        Vault(Vault.generate_key()).put(self.db, 1, {"a": 1})
        self.assertIsNone(Vault(Vault.generate_key()).get(self.db, 1))

    def test_rate_limiter_spaces_requests_after_the_burst(self):
        clock = [0.0]
        slept = []
        limiter = RateLimiter(burst=2, clock=lambda: clock[0],
                              sleep=lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)))
        for _ in range(4):
            limiter.wait("c", rate=2.0)   # 2 per second
        self.assertEqual(len(slept), 2)
        self.assertAlmostEqual(sum(slept), 1.0)


# ---------------------------------------------------------------------------
# Real adapters against the sandbox
# ---------------------------------------------------------------------------

class SandboxTestBase(SyncTestBase):
    def connect_demo(self, kind):
        r = self.client.post("/inventory/channels/demo", data={"kind": kind})
        self.assertEqual(r.status_code, 302)
        channel = self.db.execute("SELECT * FROM channels ORDER BY id DESC LIMIT 1").fetchone()
        store_id = json.loads(channel["config"])["sandbox_store_id"]
        return channel["id"], store_id

    def sandbox_qty(self, store_id, sku="MUG-01"):
        return self.db.execute("SELECT quantity FROM sandbox_listings WHERE store_id = ? AND sku = ?",
                               (store_id, sku)).fetchone()[0]

    def listing_id(self, store_id, sku="MUG-01"):
        return self.db.execute("SELECT id FROM sandbox_listings WHERE store_id = ? AND sku = ?",
                               (store_id, sku)).fetchone()[0]

    def finance_sales(self):
        return self.db.execute(
            "SELECT s.total_cents, s.payment_method, s.note, i.product_id, i.quantity, "
            "i.unit_price_cents, i.unit_cost_cents FROM sales s JOIN sale_items i ON i.sale_id = s.id "
            "ORDER BY s.id").fetchall()


class ShopifySandboxTests(SandboxTestBase):
    def setUp(self):
        super().setUp()
        self.channel_id, self.store_id = self.connect_demo("shopify")

    def test_first_sync_overwrites_stale_channel_quantity(self):
        self.assertEqual(self.dispatch()["done"], 1)
        self.assertEqual(self.sandbox_qty(self.store_id), 10)
        listing = self.db.execute("SELECT * FROM channel_listings").fetchone()
        self.assertTrue(listing["external_id"].startswith("gid://shopify/InventoryItem/"))

    def test_order_webhook_lowers_stock_once(self):
        self.dispatch()
        r = self.client.post(f"/sandbox/{self.store_id}/buy/{self.listing_id(self.store_id)}",
                             data={"quantity": "2"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.stock(self.mug), 8)
        move = self.db.execute("SELECT * FROM stock_movements ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((move["delta"], move["reason"], move["source"]), (-2, "sale", "channel:shopify"))

        # Shopify retries webhooks: the same order id must not count twice.
        secret = self.db.execute("SELECT webhook_secret FROM sandbox_stores").fetchone()[0]
        order_id = self.db.execute("SELECT external_id FROM channel_orders").fetchone()[0]
        body = json.dumps({"id": int(order_id), "line_items": [{"sku": "MUG-01", "quantity": 2}]}).encode()
        signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
        r = self.client.post(f"/inventory/webhooks/{self.channel_id}", data=body, headers={
            "X-Shopify-Topic": "orders/create", "X-Shopify-Hmac-Sha256": signature})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.stock(self.mug), 8)
        self.assertEqual(len(self.finance_sales()), 1)   # one receipt, not two

    def test_order_appears_in_finances(self):
        self.dispatch()
        with self.db:  # the channel charges its own price, not ours
            self.db.execute("UPDATE sandbox_listings SET price_cents = 1500")
        self.client.post(f"/sandbox/{self.store_id}/buy/{self.listing_id(self.store_id)}", data={"quantity": "2"})
        [sale] = self.finance_sales()
        self.assertEqual((sale["total_cents"], sale["payment_method"]), (3000, "card"))
        self.assertEqual((sale["product_id"], sale["quantity"], sale["unit_price_cents"], sale["unit_cost_cents"]),
                         (self.mug, 2, 1500, 400))
        self.assertIn("Shopify order", sale["note"])

    def test_deleting_the_finance_sale_restocks(self):
        from finances.service import delete_sale
        self.dispatch()
        self.client.post(f"/sandbox/{self.store_id}/buy/{self.listing_id(self.store_id)}", data={"quantity": "3"})
        sale_id = self.db.execute("SELECT id FROM sales").fetchone()[0]
        delete_sale(self.db, 1, sale_id)
        self.assertEqual(self.stock(self.mug), 10)

    def test_forged_webhook_is_rejected(self):
        body = json.dumps({"id": 1, "line_items": [{"sku": "MUG-01", "quantity": 5}]}).encode()
        r = self.client.post(f"/inventory/webhooks/{self.channel_id}", data=body, headers={
            "X-Shopify-Topic": "orders/create", "X-Shopify-Hmac-Sha256": "bm90LXJlYWw="})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.stock(self.mug), 10)

    def test_outage_retries_then_recovers(self):
        self.client.post(f"/sandbox/{self.store_id}/outage")
        self.assertEqual(self.dispatch()["retry"], 1)
        self.assertIn("503", self.outbox()[0]["last_error"])
        self.client.post(f"/sandbox/{self.store_id}/outage")
        self.assertEqual(self.dispatch(utcnow() + timedelta(minutes=5))["done"], 1)

    def test_revoked_token_needs_reconnect(self):
        self.client.post(f"/sandbox/{self.store_id}/revoke")
        self.dispatch()
        self.assertEqual(self.db.execute("SELECT needs_reconnect FROM channels").fetchone()[0], 1)
        self.client.post(f"/inventory/channels/{self.channel_id}/reconnect")
        self.assertEqual(self.dispatch()["done"], 1)

    def test_reconciler_fixes_drift_made_on_the_channel(self):
        self.dispatch()
        self.client.post(f"/sandbox/{self.store_id}/listings/{self.listing_id(self.store_id)}/quantity",
                         data={"quantity": "99"})
        stats = reconcile_once(self.db, self.vault, self.transport_for)
        self.assertEqual(stats, {"checked": 1, "drift": 1})
        self.dispatch()
        self.assertEqual(self.sandbox_qty(self.store_id), 10)
        self.assertEqual(reconcile_once(self.db, self.vault, self.transport_for)["drift"], 0)

    def test_product_missing_on_channel_dies_until_listed(self):
        self.product("CUP-02", "Cup", stock=4)
        manage.link_unlinked(self.db, 1, self.channel_id)
        self.dispatch()
        dead = [r for r in self.outbox() if r["status"] == "dead"]
        self.assertEqual(len(dead), 1)
        self.assertIn("CUP-02", dead[0]["last_error"])
        self.client.post(f"/sandbox/{self.store_id}/listings", data={"sku": "cup-02", "title": "Cup", "price": "9.00"})
        retry_dead(self.db, 1, dead[0]["id"])
        self.dispatch()
        self.assertEqual(self.sandbox_qty(self.store_id, "CUP-02"), 4)

    def test_remove_channel_cleans_up(self):
        self.dispatch()
        self.client.post(f"/inventory/channels/{self.channel_id}/remove")
        for table in ("channels", "channel_listings", "sync_outbox", "credentials", "sandbox_stores"):
            self.assertEqual(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
        self.assertEqual(self.stock(self.mug), 10)


class EtsySandboxTests(SandboxTestBase):
    def setUp(self):
        super().setUp()
        self.channel_id, self.store_id = self.connect_demo("etsy")

    def test_push_is_read_modify_write_and_keeps_price(self):
        self.assertEqual(self.dispatch()["done"], 1)
        row = self.db.execute("SELECT * FROM sandbox_listings").fetchone()
        self.assertEqual((row["quantity"], row["price_cents"]), (10, 1250))

    def test_orders_are_polled_once(self):
        self.dispatch()
        self.client.post(f"/sandbox/{self.store_id}/buy/{self.listing_id(self.store_id)}", data={"quantity": "3"})
        self.assertEqual(self.stock(self.mug), 10)        # nothing until we poll
        self.assertEqual(poll_orders_once(self.db, self.vault, self.transport_for), 1)
        self.assertEqual(self.stock(self.mug), 7)
        self.assertEqual(poll_orders_once(self.db, self.vault, self.transport_for), 0)
        self.assertEqual(self.stock(self.mug), 7)
        [sale] = self.finance_sales()
        self.assertEqual((sale["total_cents"], sale["quantity"], sale["unit_price_cents"]), (3750, 3, 1250))
        self.assertIn("Etsy order", sale["note"])

    def test_expired_token_is_refreshed_and_saved(self):
        secrets = self.vault.get(self.db, self.channel_id)
        old = secrets["access_token"]
        with self.db:
            self.vault.put(self.db, self.channel_id, dict(secrets, expires_at=0))
        self.assertEqual(self.dispatch()["done"], 1)
        self.assertNotEqual(self.vault.get(self.db, self.channel_id)["access_token"], old)

    def test_oversold_order_stops_at_zero(self):
        self.dispatch()
        with self.db:  # the channel still shows more than we have
            self.db.execute("UPDATE sandbox_listings SET quantity = 50")
        self.client.post(f"/sandbox/{self.store_id}/buy/{self.listing_id(self.store_id)}", data={"quantity": "12"})
        poll_orders_once(self.db, self.vault, self.transport_for)
        self.assertEqual(self.stock(self.mug), 0)
        summary = self.db.execute("SELECT summary FROM channel_orders").fetchone()[0]
        self.assertIn("OVERSOLD by 2", summary)
        [sale] = self.finance_sales()   # only what left stock is on the receipt
        self.assertEqual(sale["quantity"], 10)
        self.assertIn("oversold", sale["note"])


class CustomSiteSandboxTests(SandboxTestBase):
    def test_signed_push_is_accepted(self):
        _, store_id = self.connect_demo("custom")
        self.assertEqual(self.dispatch()["done"], 1)
        self.assertEqual(self.sandbox_qty(store_id), 10)
        detail = self.db.execute("SELECT detail FROM sandbox_log ORDER BY id DESC").fetchone()[0]
        self.assertIn("signature verified", detail)


class PageTests(SandboxTestBase):
    def test_pages_render(self):
        _, store_id = self.connect_demo("shopify")
        self.dispatch()
        for url in ("/inventory/channels", "/inventory/sync", "/inventory/sync?live=1",
                    f"/sandbox/{store_id}/", "/sandbox/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_service_business_cannot_reach_channels(self):
        with self.client.session_transaction() as s:
            s["business_id"] = 2
        self.assertEqual(self.client.get("/inventory/channels").status_code, 404)
        self.assertEqual(self.client.post("/inventory/channels/demo", data={"kind": "shopify"}).status_code, 404)

    def test_webhook_for_unknown_channel_is_404(self):
        self.assertEqual(self.client.post("/inventory/webhooks/999", data=b"{}").status_code, 404)

    def test_real_shopify_form_is_validated(self):
        r = self.client.post("/inventory/channels/connect/shopify", data={"shop": "not a shop"},
                             follow_redirects=True)
        self.assertIn(b"myshopify.com", r.data)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM channels").fetchone()[0], 0)

    def test_sync_now_without_worker_explains(self):
        r = self.client.post("/inventory/sync/run", follow_redirects=True)
        self.assertIn(b"inventory-worker", r.data)


if __name__ == "__main__":
    unittest.main()
